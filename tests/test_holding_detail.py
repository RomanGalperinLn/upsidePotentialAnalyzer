"""Phase 2 tests (§8.2) — single-security composition + detail-vs-table consistency.

The headline guard: the detail view's analyst/fundamentals fields are copied
VERBATIM from the holdings-table row, so they can never diverge from it; beta/
R²/volatility/contribution are computed via the reused analytics.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import analytics as an
from fund_analyzer import holding_detail as hd
from fund_analyzer.report.narrative import check_compliance

# a realistic holdings-table row (the shape report_to_result emits)
ROW = {
    "symbol": "NVDA", "name": "NVIDIA Corp", "sector": "Technology", "weight": 0.076,
    "price": 200.0, "target": 290.0, "target_low": 240.0, "target_high": 340.0,
    "target_stat": "median", "upside": 0.45, "n_analysts": 42, "dispersion": 0.34,
    "flags": ["wide-dispersion"], "forward_pe": 32.5, "trailing_pe": 55.0,
    "market_cap": 3.2e12, "quote_type": "EQUITY",
}

IDX = pd.bdate_range("2022-01-01", periods=520)


def _series(seed, drift=0.0005, vol=0.02):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, len(IDX))), index=IDX)


def _detail(**over):
    kw = dict(fund_symbol="QQQ", benchmark_symbol="VTI", window="1Y", frequency="weekly",
              symbol_prices=_series(1), fund_prices=_series(2), benchmark_prices=_series(3),
              as_of="2024-01-01")
    kw.update(over)
    return hd.compose_holding_detail(ROW, **kw)


class TestConsistency:
    """The detail's analyst/fundamentals fields EQUAL the holdings row exactly."""

    @pytest.mark.parametrize("field", [
        "target", "upside", "target_low", "target_high", "target_stat",
        "n_analysts", "dispersion", "forward_pe", "trailing_pe", "market_cap",
    ])
    def test_field_matches_row_verbatim(self, field):
        d = _detail()
        assert getattr(d, field) == ROW[field]        # never recomputed, never diverges

    def test_identity_fields_match_row(self):
        d = _detail()
        assert d.symbol == "NVDA" and d.name == "NVIDIA Corp"
        assert d.sector == "Technology" and d.weight_in_fund == 0.076
        assert d.flags == ["wide-dispersion"]

    def test_to_dict_target_upside_equal_row(self):
        d = _detail().to_dict()
        assert d["target"] == ROW["target"] and d["upside"] == ROW["upside"]
        assert d["n_analysts"] == ROW["n_analysts"]


class TestSensitivity:
    def test_beta_computed_via_regress_matches_reference(self):
        # construct the symbol as 1.5×fund returns so beta-to-fund ≈ 1.5
        fund_p = _series(10)
        fund_r = an.to_returns(fund_p, "weekly")
        sym_r = 1.5 * fund_r
        sym_p = (1 + sym_r).cumprod() * 100
        d = hd.compose_holding_detail(
            ROW, fund_symbol="QQQ", benchmark_symbol=None, window="3Y", frequency="weekly",
            symbol_prices=sym_p, fund_prices=fund_p, benchmark_prices=None)
        assert d.beta_to_fund == pytest.approx(1.5, abs=0.05)
        assert d.r2_to_fund == pytest.approx(1.0, abs=0.01)   # perfectly explained
        # and it equals a direct regress call (same method as the report)
        ref = an.regress(an.to_returns(an.window_slice(sym_p, "3Y"), "weekly"),
                         an.to_returns(an.window_slice(fund_p, "3Y"), "weekly"), 0.0, "weekly")
        assert d.beta_to_fund == pytest.approx(ref.beta)

    def test_volatility_and_observations_present(self):
        d = _detail()
        assert d.volatility_annual is not None and d.volatility_annual > 0
        assert d.observations > 0


class TestHistoryAndContribution:
    def test_rebased_starts_at_100(self):
        d = _detail()
        assert d.rebased is not None
        for key in d.rebased["order"]:
            assert d.rebased[key][0] == pytest.approx(100.0)
        assert "NVDA" in d.rebased["order"] and "QQQ" in d.rebased["order"]

    def test_contribution_equals_weight_times_window_return(self):
        d = _detail()
        assert d.window_return is not None
        assert d.contribution == pytest.approx(ROW["weight"] * d.window_return)


class TestNonAnalyzable:
    def test_non_equity_row_returns_shell(self):
        cash = {"symbol": "CASH", "weight": 0.02, "flags": ["non-equity"]}
        d = hd.compose_holding_detail(cash, fund_symbol="QQQ", benchmark_symbol="VTI")
        assert d.analyzable is False
        assert d.beta_to_fund is None and d.rebased is None
        assert any("No security-level analysis" in c for c in d.caveats)


class TestFundamentalsAndCompliance:
    def test_fundamentals_note_when_not_configured(self):
        d = _detail(fundamentals=None, fundamentals_configured=False)
        assert d.fundamentals is None and d.fundamentals_note is not None
        assert "require a configured data provider" in d.fundamentals_note

    def test_fundamentals_block_when_provided(self):
        d = _detail(fundamentals={"pe": 30, "roe": 0.4}, fundamentals_configured=True)
        assert d.fundamentals == {"pe": 30, "roe": 0.4} and d.fundamentals_note is None

    def test_all_caveats_and_fields_compliance_clean(self):
        d = _detail()
        for c in d.caveats:
            assert check_compliance(c) == [], c
        # no banned/advisory tokens anywhere in the string fields
        text = " ".join(str(v) for v in d.to_dict().values() if isinstance(v, str))
        assert check_compliance(text) == []
        assert "best" not in text.lower()

    def test_cross_fund_context_passthrough(self):
        d = _detail(cross_fund={"funds": ["SPY", "VUG"], "combined_exposure": 0.12})
        assert d.also_held_in == ["SPY", "VUG"] and d.combined_exposure == 0.12
