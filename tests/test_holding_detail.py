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


# --- Phase 3 (§8.4): full-holdings show-more split -------------------------

def _rows(n, base=0.10, step=0.003):
    return [{"symbol": f"S{i}", "weight": max(base - i * step, 0.001), "quote_type": "EQUITY"}
            for i in range(n)]


class TestHoldingsSplit:
    def test_default_count_split_and_tail_disclosure(self):
        rows = _rows(40)
        sp = hd.holdings_table_split(rows, default_count=25, total_holdings_count=352,
                                     unanalyzed_tail=0.22)
        assert sp["shown_count"] == 25 and sp["hidden_count"] == 15
        assert sp["analyzed_count"] == 40
        assert sp["unanalyzed_count"] == 352 - 40           # 312 more not analyzed
        assert "312 more holdings not analyzed" in sp["coverage_note"]
        assert "22%" in sp["coverage_note"]

    def test_small_set_shows_all(self):
        sp = hd.holdings_table_split(_rows(10), default_count=25)
        assert sp["shown_count"] == 10 and sp["hidden_count"] == 0

    def test_coverage_mode_reaches_threshold(self):
        rows = [{"symbol": "A", "weight": 0.5}, {"symbol": "B", "weight": 0.3},
                {"symbol": "C", "weight": 0.15}, {"symbol": "D", "weight": 0.05}]
        sp = hd.holdings_table_split(rows, use_coverage=True, coverage=0.90)
        # A+B+C = 0.95 ≥ 0.90 → 3 shown
        assert sp["shown_count"] == 3 and sp["hidden_count"] == 1
        assert sp["shown_weight"] == pytest.approx(0.95)

    def test_weight_arithmetic_conserved(self):
        rows = _rows(30)
        sp = hd.holdings_table_split(rows, default_count=20)
        assert sp["shown_weight"] + sp["hidden_weight"] == pytest.approx(
            sum(r["weight"] for r in rows))

    def test_analyzable_flags_non_equity_not_clickable(self):
        rows = [{"symbol": "AAPL", "weight": 0.1, "quote_type": "EQUITY"},
                {"symbol": "CASH", "weight": 0.05, "flags": ["non-equity"]},
                {"symbol": "SHORT", "weight": -0.02, "quote_type": "EQUITY"}]
        sp = hd.holdings_table_split(rows)
        assert sp["analyzable"]["AAPL"] is True
        assert sp["analyzable"]["CASH"] is False       # non-equity → not clickable
        assert sp["analyzable"]["SHORT"] is False       # negative weight

    def test_is_row_analyzable(self):
        assert hd.is_row_analyzable({"symbol": "NVDA", "weight": 0.05, "quote_type": "EQUITY"})
        assert not hd.is_row_analyzable({"symbol": "", "weight": 0.05})
        assert not hd.is_row_analyzable({"symbol": "CASH", "flags": ["non-equity"]})


# --- Phase 5 (§8.3): cross-fund context reuses look-through math ------------

class TestCrossFund:
    def test_combined_exposure_equals_lookthrough_sum(self):
        from fund_analyzer import portfolio_lookthrough as plt
        # user holds AAPL directly 15% and via QQQ (50% × 0.4) — look-through sum
        pos = {"AAPL": 0.15, "QQQ": 0.50, "VOO": 0.35}
        funds = {"QQQ": [{"symbol": "AAPL", "weight": 0.4}, {"symbol": "MSFT", "weight": 0.6}],
                 "VOO": [{"symbol": "AAPL", "weight": 0.2}, {"symbol": "MSFT", "weight": 0.8}]}
        lt = plt.look_through(pos, funds)
        aapl_exp = next(e for e in lt.exposures if e.symbol == "AAPL")
        exposure = {"total_weight": aapl_exp.total_weight,
                    "sources": [{"source": s.source, "weight": s.weight} for s in aapl_exp.sources]}
        ctx = hd.cross_fund_context("AAPL", current_fund="__none__", portfolio_exposure=exposure)
        # combined = 0.15 direct + 0.50*0.4 via QQQ + 0.35*0.2 via VOO = 0.15+0.20+0.07 = 0.42
        assert ctx["combined_exposure"] == pytest.approx(0.42)
        assert "QQQ" in ctx["funds"] and "VOO" in ctx["funds"]

    def test_session_funds_lists_other_funds(self):
        session = {"QQQ": {"NVDA": 0.08, "AAPL": 0.09}, "SPY": {"NVDA": 0.05}}
        ctx = hd.cross_fund_context("NVDA", current_fund="QQQ", session_funds=session)
        assert ctx["funds"] == ["SPY"]          # QQQ excluded (current), SPY listed
        assert ctx["combined_exposure"] is None  # no fabricated number without weights

    def test_only_in_current_fund_returns_none(self):
        ctx = hd.cross_fund_context("XYZ", current_fund="QQQ",
                                    session_funds={"QQQ": {"XYZ": 0.1}, "SPY": {"AAA": 0.1}})
        assert ctx is None


# --- Phase 4/5 (§8.5 stale-view guard, §8.6 compliance) --------------------

import json as _json
import threading as _threading
import time as _time

from fund_analyzer.api import Api


class TestStaleViewGuard:
    def test_switching_symbols_drops_the_stale_one(self, monkeypatch):
        # open A (slow) then B on the "holding" channel → A's result is dropped (§3.7)
        gate = _threading.Event()

        def slow(fund, symbol, **k):
            if symbol == "SLOW":
                gate.wait(timeout=5)
            return {"symbol": symbol, "analyzable": True}

        monkeypatch.setattr("fund_analyzer.engine.analyze_holding", slow)
        messages = []
        done = _threading.Event()

        def cap(script):
            payload = _json.loads(script[len("window.__bridge.push("):-1])
            messages.append(payload)
            if payload.get("type") in ("done", "error"):
                done.set()

        api = Api(max_workers=2)
        api.set_evaluate_js(cap)
        try:
            first = api.start_holding_detail("QQQ", "SLOW")
            _time.sleep(0.05)
            api.start_holding_detail("QQQ", "FAST")   # supersedes on the holding channel
            assert done.wait(timeout=5)
            gate.set()
            _time.sleep(0.1)
            # nothing from the superseded first (stale) task reached the view
            assert all(m["task_id"] != first["task_id"] for m in messages)
            assert messages[-1]["data"]["symbol"] == "FAST"
        finally:
            api.shutdown()


class TestComplianceStrings:
    def test_all_detail_and_attribution_boilerplate_clean(self):
        from fund_analyzer import attribution as at
        strings = [hd.TARGET_CAVEAT, hd.R2_CAVEAT, hd.PAST_PERF_CAVEAT,
                   at.ATTRIBUTION_CAVEAT, at.contributor_label("1Y"), at.detractor_label("1Y")]
        for s in strings:
            assert check_compliance(s) == [], s
            assert "best" not in s.lower() and "top pick" not in s.lower()
