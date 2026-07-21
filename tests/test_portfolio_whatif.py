"""Phase 6 tests (§12.6) — what-if rebalancing + compliance guard."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import portfolio
from fund_analyzer.report.narrative import check_compliance


def _cov(sigmas, corr):
    d = np.diag(sigmas)
    return d @ np.asarray(corr) @ d


M = np.array([0.010, 0.012, 0.009])
C = _cov([0.05, 0.055, 0.048], [[1, 0.6, 0.5], [0.6, 1, 0.45], [0.5, 0.45, 1]])
BETAS = np.array([0.8, 1.2, 0.6])


class TestWhatIfRecompute:
    def test_moments_and_beta_linear(self):
        w = [0.5, 0.3, 0.2]
        out = portfolio.recompute_moments(M, C, w, rf=0.001, betas=BETAS)
        assert out["mean"] == pytest.approx(float(np.array(w) @ M))
        assert out["beta"] == pytest.approx(float(np.array(w) @ BETAS))
        assert out["raw_sum"] == pytest.approx(1.0)

    def test_auto_renormalize_reports_raw_sum(self):
        out = portfolio.recompute_moments(M, C, [1.0, 1.0, 0.0], rf=0.0)  # raw sum 2
        assert out["raw_sum"] == pytest.approx(2.0)
        # normalized weights (0.5, 0.5, 0) → mean is their average
        assert out["mean"] == pytest.approx((M[0] + M[1]) / 2)


class TestChangeList:
    def test_delta_weight_shares_dollars(self):
        current = {"AAPL": 0.5, "MSFT": 0.5}
        target = {"AAPL": 0.7, "MSFT": 0.3}
        changes = portfolio.change_list(current, target, prices={"AAPL": 200.0, "MSFT": 100.0},
                                        total_value=10_000.0)
        by = {c.ticker: c for c in changes}
        assert by["AAPL"].delta_weight == pytest.approx(0.2)
        # Δ$ = Δweight × total = 0.2 × 10000 = 2000; Δshares = 2000/200 = 10
        assert by["AAPL"].delta_dollars == pytest.approx(2000.0)
        assert by["AAPL"].delta_shares == pytest.approx(10.0)
        assert by["MSFT"].delta_dollars == pytest.approx(-2000.0)
        assert by["MSFT"].delta_shares == pytest.approx(-20.0)

    def test_change_list_without_values_has_only_weights(self):
        changes = portfolio.change_list({"A": 0.5}, {"A": 0.6, "B": 0.4})
        by = {c.ticker: c for c in changes}
        assert by["B"].delta_weight == pytest.approx(0.4)
        assert by["B"].delta_shares is None and by["B"].delta_dollars is None


class TestPresetScenarios:
    def _est(self):
        rng = np.random.RandomState(0)
        idx = pd.bdate_range("2021-01-01", periods=260)
        prices = {t: pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, 260)), index=idx)
                  for t in ("A", "B", "C")}
        return portfolio.estimate_from_prices(prices, frequency="daily", min_obs=50)

    def test_presets_land_on_named_portfolios(self):
        est = self._est()
        presets = portfolio.preset_scenarios(est, {"A": 0.6, "B": 0.2, "C": 0.2}, rf_period=0.0001)
        assert set(presets) == {"current", "mvp", "tangency", "equal_weight"}
        # equal weight really is equal
        assert np.allclose(presets["equal_weight"].weights, np.ones(3) / 3)
        # the MVP preset matches the standalone constrained MVP
        mvp = portfolio.constrained_mvp(est.m, est.C, allow_shorts=False)
        assert np.allclose(presets["mvp"].weights, mvp.weights, atol=1e-6)
        # current preset reflects the given (renormalized) weights
        assert np.allclose(presets["current"].weights, [0.6, 0.2, 0.2])


class TestCompliance:
    def _analysis(self):
        rng = np.random.RandomState(1)
        idx = pd.bdate_range("2021-01-01", periods=260)
        prices = {t: pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, 260)), index=idx)
                  for t in ("A", "B", "C", "D")}
        est = portfolio.estimate_from_prices(prices, frequency="daily", min_obs=50)
        return est, portfolio.analyze_portfolio(est, {"A": 0.7, "B": 0.1, "C": 0.1, "D": 0.1},
                                                market_proxy="VTI", rf_period=0.0001)

    def test_change_list_heading_is_clean(self):
        assert check_compliance(portfolio.CHANGE_LIST_TITLE) == []
        # explicitly: no buy/sell/suggested-trade verbs
        assert "suggested" not in portfolio.CHANGE_LIST_TITLE.lower()
        assert "hypothetical" in portfolio.CHANGE_LIST_TITLE.lower()

    def test_generated_narrative_is_clean(self):
        est, an = self._analysis()
        trace = portfolio.trace_frontier(est.m, est.C, allow_shorts=False, n_points=25)
        gap = portfolio.efficiency_gap(portfolio._make_portfolio("cur", an.weights, est.m, est.C, 0.0001), trace)
        for sentence in portfolio.describe_portfolio(an, gap, window="3Y"):
            assert check_compliance(sentence) == [], sentence

    def test_disclaimers_carry_required_framing(self):
        # the fixed boilerplate must state the hypothetical / not-advice framing
        assert "hypothetical" in portfolio.WHATIF_DISCLAIMER.lower()
        assert "not a recommendation" in portfolio.WHATIF_DISCLAIMER.lower()
        assert "estimation error" in portfolio.PORTFOLIO_DISCLAIMER.lower()
        assert "not predictions or advice" in portfolio.PORTFOLIO_DISCLAIMER.lower()

    def test_tangency_caveat_mentions_instability(self):
        est, _ = self._analysis()
        tan = portfolio.tangency_portfolio(est.m, est.C, rf=0.0001)
        assert "sensitive" in (tan.note or "").lower()
