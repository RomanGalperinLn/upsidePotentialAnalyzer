"""§2/§9.2/§11: upside math, renormalization, zero coverage, sanity gates. Offline."""
from datetime import datetime, timedelta, timezone

import pytest

from spyglass.compute import aggregate, build_row, coverage_warnings
from spyglass.models import Holding, PriceTarget, Quote

NOW = datetime.now(timezone.utc)


def h(sym="AAPL", weight=0.05, cls="equity", raw=None):
    return Holding(raw_symbol=raw or sym, symbol=sym, name=f"{sym} Inc",
                   weight=weight, asset_class=cls)


def q(price=100.0, cur="USD", sym="AAPL"):
    return Quote(symbol=sym, price=price, currency=cur, as_of=NOW)


def t(mean=110.0, n=10, cur=None, sym="AAPL", as_of=None):
    return PriceTarget(symbol=sym, mean=mean, median=None, high=None, low=None,
                       n_analysts=n, currency=cur, provider="yfinance",
                       as_of=as_of or NOW)


# ---------------- per-row status ----------------

def test_ok_row_upside_math():
    row = build_row(h(), q(price=100), t(mean=110))
    assert row.status == "ok"
    assert row.upside_pct == pytest.approx(0.10)


def test_low_confidence_flag_under_3_analysts():
    row = build_row(h(), q(), t(n=2))
    assert row.status == "ok" and "low_confidence" in row.flags
    # unknown count is NOT low confidence (unknown != low)
    row2 = build_row(h(), q(), t(n=None))
    assert row2.status == "ok" and "low_confidence" not in row2.flags


def test_min_analysts_filter_demotes_to_no_coverage():
    row = build_row(h(), q(), t(n=4), min_analysts=5)
    assert row.status == "no_coverage"


def test_no_target_is_no_coverage():
    assert build_row(h(), q(), None).status == "no_coverage"


def test_non_equity_and_unresolved():
    cash = Holding("CASH", None, "US Dollar", 0.01, "cash")
    assert build_row(cash, None, None).status == "not_equity"
    unres = Holding("???", None, "Mystery", 0.01, "equity")
    assert build_row(unres, None, None).status == "resolution_failed"


def test_missing_quote_is_fetch_error():
    assert build_row(h(), None, t()).status == "fetch_error"


def test_currency_conflict_excluded_never_converted():
    row = build_row(h(), q(cur="USD"), t(cur="TWD"))
    assert row.status == "data_conflict"
    assert row.upside_pct is None
    # provider currency None (yfinance) => presumed listing currency, no conflict
    assert build_row(h(), q(cur="TWD"), t(cur=None)).status == "ok"


@pytest.mark.parametrize("price,mean", [(0.0, 100.0), (-1.0, 100.0), (100.0, 0.0), (100.0, -5.0)])
def test_sanity_nonpositive(price, mean):
    row = build_row(h(), q(price=price), t(mean=mean))
    assert row.status == "suspect"


def test_sanity_absurd_upside():
    row = build_row(h(), q(price=1.0), t(mean=5.0))   # +400%
    assert row.status == "suspect"
    assert any("upside" in f for f in row.flags)


def test_sanity_implausible_timestamp():
    stale = build_row(h(), q(), t(as_of=NOW - timedelta(days=500)))
    assert stale.status == "suspect"
    future = build_row(h(), q(), t(as_of=NOW + timedelta(days=2)))
    assert future.status == "suspect"


# ---------------- aggregation ----------------

def _rows():
    return [
        build_row(h("A", 0.10), q(sym="A", price=100), t(sym="A", mean=110)),   # +10%
        build_row(h("B", 0.05), q(sym="B", price=100), t(sym="B", mean=130)),   # +30%
        build_row(h("C", 0.05), q(sym="C"), None),                              # no coverage
        build_row(Holding("CASH", None, "USD", 0.02, "cash"), None, None),      # not equity
    ]


def test_weighted_renormalizes_over_covered_weight_only():
    rep = aggregate("F", "Fund", "ETF", _rows(), [], 10)
    # covered: A(0.10,+10%) B(0.05,+30%) -> (0.10*0.10 + 0.05*0.30)/0.15
    assert rep.weighted_upside_covered == pytest.approx((0.10 * 0.10 + 0.05 * 0.30) / 0.15)
    assert rep.mean_upside_covered == pytest.approx((0.10 + 0.30) / 2)
    assert rep.covered_count == 2 and rep.total_count == 4
    assert rep.covered_weight == pytest.approx(0.15)
    assert rep.top10_weight == pytest.approx(0.22)


def test_zero_coverage_yields_none_aggregates():
    rows = [build_row(h("A", 0.1), q(sym="A"), None)]
    rep = aggregate("F", "Fund", "ETF", rows, [], 10)
    assert rep.weighted_upside_covered is None
    assert rep.mean_upside_covered is None
    warns = coverage_warnings(rep)
    assert any("NO holdings had usable analyst coverage" in w for w in warns)


def test_suspect_rows_excluded_from_aggregates():
    rows = [
        build_row(h("A", 0.10), q(sym="A", price=100), t(sym="A", mean=110)),
        build_row(h("B", 0.10), q(sym="B", price=1.0), t(sym="B", mean=50.0)),  # suspect
    ]
    rep = aggregate("F", "Fund", "ETF", rows, [], 10)
    assert rep.covered_count == 1
    assert rep.weighted_upside_covered == pytest.approx(0.10)


def test_empty_holdings_report():
    rep = aggregate("F", "Fund", "MUTUALFUND", [], ["holdings unavailable"], 10)
    assert rep.total_count == 0 and rep.weighted_upside_covered is None
    assert coverage_warnings(rep) == ["no holdings available — nothing to analyze"]
