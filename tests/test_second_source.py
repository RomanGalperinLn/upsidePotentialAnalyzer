"""Twelve Data as second source — Phases 2-3: gap-fill, cross-validation.

The load-bearing invariants: Twelve Data is only consulted when the primary has
nothing (gap-fill) or for a single high-impact figure (cross-validation); it is
attributed per-field in provenance; and — the regression that matters most —
cross-validation NEVER changes a reported number, in agreement or disagreement.
"""

from __future__ import annotations

import pytest

from fund_analyzer import second_source as ss
from fund_analyzer import stock_engine as eng
from fund_analyzer.config import Config

# Reuse the stock-engine test doubles.
from tests.test_stock_engine import FakeMarket, FakeFMP, FakeQP, NOW


class FakeTD:
    """Records calls; returns canned price/close. available() togglable."""

    def __init__(self, price=None, close=None, as_of="2026-07-31", up=True):
        self._price, self._close, self._as_of, self._up = price, close, as_of, up
        self.price_calls = 0
        self.close_calls = 0

    def available(self):
        return self._up

    def get_price(self, symbol):
        self.price_calls += 1
        return self._price

    def last_close(self, symbol):
        self.close_calls += 1
        return (self._close, self._as_of) if self._close is not None else None


def _report(td_client, price=200.0, cfg=None, cross=True):
    qp = FakeQP()
    q = qp.get_quote("NVDA")
    q.price = price
    qp.get_quote = lambda s: q            # force the price the primary reports
    config = cfg or Config(enable_cross_validation=cross)
    return eng.build_stock_report(
        "NVDA", config=config, market=FakeMarket(), quote_provider=qp,
        fmp_client=FakeFMP(), td_client=td_client, now=NOW, save_snapshot=False)


# --- pure cross-validation core ---------------------------------------------


class TestCrossValidateCore:
    def test_agreement_within_tolerance(self):
        c = ss.cross_validate(kind="price", label="current price",
                              primary_value=214.29, primary_source="Yahoo",
                              second_value=214.71, tolerance=0.01)
        assert c.agree and c.flag is None
        assert "corroborated" in c.confidence_text()

    def test_disagreement_beyond_tolerance_flags(self):
        c = ss.cross_validate(kind="target", label="analyst target",
                              primary_value=228.0, primary_source="FMP",
                              second_value=203.0, tolerance=0.10)
        assert not c.agree and c.flag == ss.FLAG_SOURCE_DISAGREEMENT
        assert c.gap_pct == "11.0%"                       # (228-203)/228
        assert "228" in c.confidence_text() and "203" in c.confidence_text()
        assert "FMP value shown" in c.confidence_text()

    @pytest.mark.parametrize("second,tol,agree", [
        (101.0, 0.01, True),      # exactly 1.0% → within (<=)
        (101.01, 0.01, False),    # just over 1%
        (100.0, 0.0, True),       # exact match at zero tolerance
        (110.0, 0.10, True),      # exactly 10%
        (110.01, 0.10, False),    # just over 10%
    ])
    def test_threshold_boundaries_exact(self, second, tol, agree):
        c = ss.cross_validate(kind="price", label="p", primary_value=100.0,
                              primary_source="X", second_value=second, tolerance=tol)
        assert c.agree is agree

    def test_missing_value_returns_none(self):
        assert ss.cross_validate(kind="price", label="p", primary_value=None,
                                 primary_source="X", second_value=1.0, tolerance=0.01) is None
        assert ss.cross_validate(kind="price", label="p", primary_value=1.0,
                                 primary_source="X", second_value=None, tolerance=0.01) is None


# --- §7.3 chain position -----------------------------------------------------


class TestChainPosition:
    def test_primary_has_price_td_not_called_for_gapfill(self):
        # Cross-validation may call last_close, but gap-fill (get_price) must NOT
        # fire when the primary already has a price.
        td = FakeTD(close=200.5)
        _report(td, price=200.0)
        assert td.price_calls == 0                        # no gap-fill needed

    def test_primary_missing_price_td_gapfills_and_attributes(self):
        td = FakeTD(price=199.5)
        rep = _report(td, price=None)
        assert td.price_calls == 1
        # value attributed to Twelve Data in provenance, never as the primary
        assert any(p["source"] == ss.SOURCE_TWELVEDATA and "current price" in p["field"]
                   for p in rep["gap_filled"])
        prov_sources = " ".join(str(r["source"]) for r in rep["provenance"])
        assert "Twelve Data" in prov_sources

    def test_td_unavailable_is_a_no_op(self):
        td = FakeTD(price=1.0, close=1.0, up=False)         # unavailable
        rep = _report(td, price=200.0)
        assert td.price_calls == 0 and td.close_calls == 0
        assert rep["cross_validation"] is None and rep["gap_filled"] == []


# --- §7.4 cross-validation: never changes a number --------------------------


class TestCrossValidationNeverChangesNumber:
    def test_agreement_keeps_primary_price(self):
        td = FakeTD(close=200.4)                            # 0.2% off → agree
        rep = _report(td, price=200.0)
        assert rep["data"]["price"] == 200.0               # UNCHANGED
        assert rep["cross_validation"]["agree"] is True
        assert rep["cross_validation"]["second_value"] == 200.4

    def test_disagreement_keeps_primary_price_and_flags(self):
        td = FakeTD(close=230.0)                            # 15% off → disagree
        rep = _report(td, price=200.0)
        assert rep["data"]["price"] == 200.0               # STILL unchanged (§7.4)
        cv = rep["cross_validation"]
        assert cv["agree"] is False and cv["flag"] == ss.FLAG_SOURCE_DISAGREEMENT
        assert ss.FLAG_SOURCE_DISAGREEMENT in rep["data"]["flags"]

    def test_cross_validation_off_makes_no_finding(self):
        td = FakeTD(close=230.0)
        rep = _report(td, price=200.0, cross=False)
        assert rep["cross_validation"] is None
        assert td.close_calls == 0                          # not consulted


# --- §7.5 confidence line + provenance surfacing ----------------------------


class TestConfidenceAndProvenance:
    def test_confidence_line_shows_corroboration(self):
        td = FakeTD(close=200.4)
        rep = _report(td, price=200.0)
        assert "corroborated by Twelve Data" in rep["data_quality"]["line"]

    def test_confidence_line_shows_disagreement(self):
        td = FakeTD(close=230.0)
        rep = _report(td, price=200.0)
        line = rep["data_quality"]["line"]
        assert "sources disagree on current price" in line and "value shown" in line
        # the disagreement fact is marked not-ok (colourable)
        corr = next(f for f in rep["data_quality"]["facts"] if f["key"] == "corroboration")
        assert corr["ok"] is False


# --- §7.6 no bulk fan-out ----------------------------------------------------


class CountingTD:
    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    def get_price(self, s):
        self.calls += 1
        return 199.0

    def last_close(self, s):
        self.calls += 1
        return (200.4, "2026-07-31")


class TestNoBulkFanOut:
    def test_single_stock_report_calls_td_at_most_twice(self):
        # A stock report fetches several PEERS; Twelve Data must be consulted for
        # the ONE subject symbol only, never fanned across peers (credit suicide).
        td = CountingTD()
        _report(td, price=200.0)
        assert td.calls <= 2                       # 1 cross-validate; no peer fan-out

    def test_screener_and_portfolio_never_construct_twelvedata(self):
        # Structural guard: the bulk entry points don't wire Twelve Data at all.
        import inspect
        from fund_analyzer import engine, portfolio_engine
        for fn in (engine.run_screen, engine.fund_active_weights):
            src = inspect.getsource(fn)
            assert "twelvedata" not in src.lower() and "build_twelvedata" not in src
        assert "twelvedata" not in inspect.getsource(portfolio_engine).lower()
