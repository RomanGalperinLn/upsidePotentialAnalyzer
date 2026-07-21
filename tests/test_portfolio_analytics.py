"""Phase 5 tests — descriptive analytics (§4) + resampled frontier cloud (§12.8)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import portfolio


def _prices_from_returns(returns_by_asset, start="2021-01-01"):
    idx = pd.bdate_range(start, periods=len(next(iter(returns_by_asset.values()))))
    return {t: pd.Series(100 * np.cumprod(1 + r), index=idx) for t, r in returns_by_asset.items()}


class TestDescriptiveAnalytics:
    def test_beta_and_portfolio_beta_linear(self):
        # Build assets on the CAPM line: Kᵢ = rF + βᵢ(K_M − rF); β of a portfolio
        # is the weighted average of asset betas (linearity of Def 5.3).
        rng = np.random.RandomState(0)
        n = 300
        rf = 0.0006
        km = rng.normal(0.0015, 0.02, n)
        betas = {"A": 0.7, "B": 1.1, "C": 1.4}
        rets = {t: rf + b * (km - rf) + rng.normal(0, 0.001, n) for t, b in betas.items()}
        prices = _prices_from_returns(rets)
        est = portfolio.estimate_from_prices(prices, frequency="daily", min_obs=50)
        # market returns through the same pipeline, aligned to the estimate window
        from fund_analyzer.analytics import to_returns
        mkt_prices = pd.Series(100 * np.cumprod(1 + km),
                               index=pd.bdate_range("2021-01-01", periods=n))
        mkt = to_returns(mkt_prices, "daily").reindex(est.returns.index).to_numpy()
        w = {"A": 0.5, "B": 0.3, "C": 0.2}
        an = portfolio.analyze_portfolio(est, w, market_returns=mkt, rf_period=rf)
        per = {r.ticker: r.beta for r in an.asset_rows}
        for t, b in betas.items():
            assert per[t] == pytest.approx(b, abs=0.05)
        # portfolio β ≈ Σ wᵢβᵢ
        expected = sum(w[t] * betas[t] for t in betas)
        assert an.beta == pytest.approx(expected, abs=0.05)

    def test_portfolio_moments_and_concentration(self):
        rng = np.random.RandomState(1)
        rets = {t: rng.normal(0.0004, 0.012, 260) for t in ("A", "B", "C", "D")}
        est = portfolio.estimate_from_prices(_prices_from_returns(rets), frequency="daily", min_obs=50)
        an = portfolio.analyze_portfolio(est, {"A": 0.25, "B": 0.25, "C": 0.25, "D": 0.25}, rf_period=0.0)
        # equal weight of 4 → effective N = 4, HHI = 0.25
        assert an.effective_n == pytest.approx(4.0)
        assert an.hhi == pytest.approx(0.25)
        assert an.std_annual == pytest.approx(an.std * np.sqrt(est.periods_per_year))

    def test_market_proxy_resolution(self):
        assert portfolio.resolve_market_proxy(["AAPL", "MSFT", "VTI"])[0] == "VTI"       # US
        assert portfolio.resolve_market_proxy(["NESN.SW", "ASML.AS", "7203.T"])[0] == "ACWX"  # intl
        assert portfolio.resolve_market_proxy(["AAPL"], explicit="SPY")[0] == "SPY"      # override


class TestBlockBootstrap:
    def test_deterministic_and_shaped(self):
        a = portfolio.block_bootstrap_indices(100, block=5, n_samples=10, seed=7)
        b = portfolio.block_bootstrap_indices(100, block=5, n_samples=10, seed=7)
        assert all(np.array_equal(x, y) for x, y in zip(a, b))         # seeded → identical
        assert all(len(idx) == 100 for idx in a)                        # truncated to T
        assert all(idx.max() < 100 and idx.min() >= 0 for idx in a)

    def test_different_seed_differs(self):
        a = portfolio.block_bootstrap_indices(100, 5, 5, seed=1)
        b = portfolio.block_bootstrap_indices(100, 5, 5, seed=2)
        assert not all(np.array_equal(x, y) for x, y in zip(a, b))


class TestResampledCloud:
    def _returns(self):
        rng = np.random.RandomState(2)
        idx = pd.bdate_range("2021-01-01", periods=300)
        return pd.DataFrame({t: rng.normal(0.0004, 0.012, 300) for t in ("A", "B", "C")}, index=idx)

    def test_seeded_cloud_reproducible(self):
        r = self._returns()
        kw = dict(B=15, block=4, seed=99, frequency="daily", n_points=15)
        c1 = portfolio.resampled_frontier_cloud(r, **kw)
        c2 = portfolio.resampled_frontier_cloud(r, **kw)
        assert len(c1.frontiers) == len(c2.frontiers)
        # first frontier identical point-for-point
        f1, f2 = c1.frontiers[0], c2.frontiers[0]
        assert np.allclose(f1.stds, f2.stds) and np.allclose(f1.means, f2.means)

    def test_all_frontiers_monotone(self):
        cloud = portfolio.resampled_frontier_cloud(self._returns(), B=20, block=4, seed=5,
                                                   frequency="daily", n_points=15)
        assert len(cloud.frontiers) >= 15
        for f in cloud.frontiers:
            stds = f.stds
            for i in range(1, len(stds)):
                assert stds[i] >= stds[i - 1] - 1e-6

    def test_disabled_skips(self):
        cloud = portfolio.resampled_frontier_cloud(self._returns(), enabled=False)
        assert cloud.enabled is False and cloud.frontiers == []
