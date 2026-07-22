"""Phase 2/3 tests (§6.1/6.2) — bubble map + quality/risk matrix (pure)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import analytics as an
from fund_analyzer import visual_analytics as va
from fund_analyzer.report.narrative import check_compliance

IDX = pd.bdate_range("2022-01-01", periods=520)


def _prices(seed, drift=0.0005, vol=0.02):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, len(IDX))), index=IDX)


# ===========================================================================
#  §6.1 — bubble map
# ===========================================================================


class TestBubbleMap:
    def _setup(self, y_axis="return"):
        holdings = [
            {"symbol": "AAA", "weight": 0.40, "name": "A", "sector": "Tech", "upside": 0.10},
            {"symbol": "BBB", "weight": 0.35, "name": "B", "sector": "Tech", "upside": 0.20},
            {"symbol": "CCC", "weight": 0.25, "name": "C", "sector": "Energy", "upside": -0.05},
        ]
        prices = {"AAA": _prices(1), "BBB": _prices(2), "CCC": _prices(3)}
        fund_p = _prices(9)
        bm = va.compute_bubble_map(holdings, prices, fund_p, window="1Y", frequency="weekly",
                                   min_obs=20, top_n=30, y_axis=y_axis)
        return holdings, prices, fund_p, bm

    def test_per_holding_values_match_hand_computed(self):
        _, prices, fund_p, bm = self._setup()
        by = {p.symbol: p for p in bm.points}
        for sym in ("AAA", "BBB", "CCC"):
            r = an.to_returns(an.window_slice(prices[sym], "1Y"), "weekly")
            assert by[sym].volatility == pytest.approx(an.annualized_volatility(r, "weekly"))
            assert by[sym].y_value == pytest.approx(an.period_return(prices[sym], "1Y"))
            # correlation hand-computed on the aligned window
            fr = an.to_returns(an.window_slice(fund_p, "1Y"), "weekly")
            a, b = an.align(r, fr)
            expected = float(np.corrcoef(a.to_numpy(), b.to_numpy())[0][1])
            assert by[sym].correlation == pytest.approx(expected)
            assert by[sym].weight == {"AAA": 0.40, "BBB": 0.35, "CCC": 0.25}[sym]

    def test_y_axis_toggle_uses_upside_from_row(self):
        holdings, _, _, bm = self._setup(y_axis="upside")
        by = {p.symbol: p for p in bm.points}
        assert by["AAA"].y_value == 0.10 and by["BBB"].y_value == 0.20   # forward, from row
        assert bm.y_axis == "upside"
        assert "upside" in bm.subtitle

    def test_top_n_and_grey_tail_sum(self):
        holdings = [{"symbol": f"S{i}", "weight": 0.02, "sector": "X"} for i in range(50)]
        prices = {f"S{i}": _prices(i + 10) for i in range(50)}
        bm = va.compute_bubble_map(holdings, prices, _prices(1), window="1Y", top_n=30, min_obs=20)
        assert len(bm.points) == 30 and bm.tail_count == 20
        # plotted + tail = analyzed weight (all 50 × 0.02 = 1.0)
        plotted_w = sum(p.weight for p in bm.points)
        assert plotted_w + bm.tail_weight == pytest.approx(1.0)
        assert any("aggregated into one bubble" in c for c in bm.caveats)

    def test_short_history_excluded_and_disclosed(self):
        short = pd.Series([100, 101, 102], index=pd.bdate_range("2023-12-01", periods=3))
        holdings = [{"symbol": "AAA", "weight": 0.6}, {"symbol": "SHORT", "weight": 0.4}]
        prices = {"AAA": _prices(1), "SHORT": short}
        bm = va.compute_bubble_map(holdings, prices, _prices(1), window="1Y", min_obs=20)
        syms = {p.symbol for p in bm.points}
        assert "SHORT" not in syms
        assert any(e["symbol"] == "SHORT" for e in bm.excluded)
        assert any("insufficient window history" in c for c in bm.caveats)

    def test_cash_excluded(self):
        holdings = [{"symbol": "AAA", "weight": 0.9}, {"symbol": "CASH", "weight": 0.1, "flags": ["non-equity"]}]
        bm = va.compute_bubble_map(holdings, {"AAA": _prices(1)}, _prices(2), window="1Y", min_obs=20)
        assert {p.symbol for p in bm.points} == {"AAA"}

    def test_determinism(self):
        a = self._setup()[3].to_dict()
        b = self._setup()[3].to_dict()
        assert a == b

    def test_subtitle_and_caveats_clean(self):
        _, _, _, bm = self._setup()
        assert check_compliance(bm.subtitle) == []
        assert check_compliance(bm.to_dict()["caveat"]) == []
        for c in bm.caveats:
            assert check_compliance(c) == []
        assert "opportunity" not in bm.subtitle.lower() and "outlier" not in bm.subtitle.lower()

    def test_fund_reference_point(self):
        _, _, fund_p, bm = self._setup()
        assert bm.fund_point is not None and bm.fund_point["symbol"] == "FUND"
        assert bm.fund_point["volatility"] == pytest.approx(
            an.annualized_volatility(an.to_returns(an.window_slice(fund_p, "1Y"), "weekly"), "weekly"))


# ===========================================================================
#  §6.2 — quality / risk matrix
# ===========================================================================

class TestQualityMatrix:
    HOLDINGS = [{"symbol": "AAA", "weight": 0.4, "name": "A"},
                {"symbol": "BBB", "weight": 0.35, "name": "B"},
                {"symbol": "CCC", "weight": 0.25, "name": "C"}]
    COMPOSITE = {"AAA": 88.0, "BBB": 42.0, "CCC": 65.0}   # v3 percentiles
    RISK = {"AAA": 0.30, "BBB": 0.22, "CCC": 0.26}

    def test_composite_percentiles_used_verbatim(self):
        m = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, self.RISK)
        by = {p.symbol: p for p in m.points}
        for s in ("AAA", "BBB", "CCC"):
            assert by[s].composite_percentile == self.COMPOSITE[s]   # exact, from v3
        assert m.y_source == "composite" and m.available

    def test_quadrant_medians(self):
        m = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, self.RISK)
        assert m.risk_median == pytest.approx(0.26)          # median of {.30,.22,.26}
        assert m.composite_median == pytest.approx(65.0)     # median of {88,42,65}

    def test_beta_axis_toggle(self):
        beta = {"AAA": 1.3, "BBB": 0.9, "CCC": 1.0}
        m = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, beta, risk_axis="beta")
        assert m.risk_axis == "beta"
        assert "beta" in m.quadrant_labels["tl"]

    def test_degradation_to_fundamentals(self):
        m = va.compute_quality_matrix(self.HOLDINGS, None, self.RISK, signals_available=False,
                                      fundamentals_by_symbol={"AAA": 70.0, "BBB": 30.0})
        assert m.y_source == "fundamentals"
        assert any("fundamentals sub-score" in c for c in m.caveats)

    def test_hidden_when_no_signals_no_fundamentals(self):
        m = va.compute_quality_matrix(self.HOLDINGS, None, self.RISK, signals_available=False)
        assert not m.available and "requires signals" in m.reason

    def test_quadrant_labels_metric_only_no_verdicts(self):
        m = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, self.RISK)
        banned = ("attractive", "avoid", "buy", "quality pick", "vulnerable", "opportunity")
        for label in m.quadrant_labels.values():
            assert check_compliance(label) == [], label
            for b in banned:
                assert b not in label.lower()
        assert check_compliance(m.to_dict()["caveat"]) == []

    def test_determinism(self):
        a = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, self.RISK).to_dict()
        b = va.compute_quality_matrix(self.HOLDINGS, self.COMPOSITE, self.RISK).to_dict()
        assert a == b
