"""Phase 1 tests (§6.3/6.4) — active weights, active share, fee drag (pure)."""

from __future__ import annotations

import pytest

from fund_analyzer import active_weights as aw
from fund_analyzer.report.narrative import check_compliance


def _rows(pairs, sector="Technology"):
    return [{"symbol": s, "weight": w, "name": s, "sector": sector} for s, w in pairs]


class TestActiveShare:
    def test_identical_holdings_zero(self):
        f = {"AAPL": 0.5, "MSFT": 0.5}
        assert aw.compute_active_share(f, f) == pytest.approx(0.0)

    def test_disjoint_holdings_one(self):
        f = {"AAPL": 0.5, "MSFT": 0.5}
        b = {"XOM": 0.5, "CVX": 0.5}
        assert aw.compute_active_share(f, b) == pytest.approx(1.0)

    def test_hand_computed(self):
        # fund: AAPL 40, MSFT 30, NVDA 30 ; bench: AAPL 20, MSFT 20, XOM 60
        f = {"AAPL": 0.40, "MSFT": 0.30, "NVDA": 0.30}
        b = {"AAPL": 0.20, "MSFT": 0.20, "XOM": 0.60}
        # Σ|Δ| = |.2| + |.1| + |.3| + |.6| = 1.2 → /2 = 0.6
        assert aw.compute_active_share(f, b) == pytest.approx(0.6)
        assert aw.active_share_read(0.6) == "moderately different from the benchmark"


class TestActiveWeights:
    def test_per_holding_and_sector_active(self):
        fund = _rows([("AAPL", 0.4), ("MSFT", 0.3), ("NVDA", 0.3)])
        bench = _rows([("AAPL", 0.2), ("MSFT", 0.2), ("XOM", 0.6)], sector="Energy")
        res = aw.compute_active_analysis("QQQ", "VTI", fund, bench,
                                         fund_expense=0.002, benchmark_expense=0.0003)
        by = {a.symbol: a for a in res.active_weights}
        assert by["AAPL"].active_weight == pytest.approx(0.2)   # 0.4 - 0.2
        assert by["XOM"].active_weight == pytest.approx(-0.6)   # 0 - 0.6
        assert res.active_share == pytest.approx(0.6)
        # top overweight is AAPL/NVDA(+0.3), top underweight XOM(-0.6)
        assert res.overweights(1)[0].symbol in ("NVDA", "AAPL")
        assert res.underweights(1)[0].symbol == "XOM"

    def test_cash_and_non_equity_excluded(self):
        fund = _rows([("AAPL", 0.6)]) + [{"symbol": "CASH", "weight": 0.1, "flags": ["non-equity"]},
                                         {"symbol": "SHORT", "weight": -0.05}]
        bench = _rows([("AAPL", 0.5), ("MSFT", 0.5)])
        res = aw.compute_active_analysis("F", "B", fund, bench)
        syms = {a.symbol for a in res.active_weights}
        assert "CASH" not in syms and "SHORT" not in syms
        assert "CASH" in res.excluded

    def test_partial_benchmark_coverage_caveat(self):
        fund = _rows([("AAPL", 0.5), ("MSFT", 0.5)])
        bench = _rows([("AAPL", 0.3), ("MSFT", 0.3)])   # sums to 0.6 (top-10 only)
        res = aw.compute_active_analysis("F", "B", fund, bench, benchmark_full=False, min_coverage=0.9)
        # coverage 0.6 < 0.9 and not full → suppressed
        assert res.suppressed and res.active_share is None
        assert any("suppressed" in c for c in res.caveats)

    def test_partial_but_above_min_gives_caveat_not_suppress(self):
        fund = _rows([("AAPL", 0.5), ("MSFT", 0.5)])
        bench = _rows([("AAPL", 0.48), ("MSFT", 0.47)])   # sums to 0.95
        res = aw.compute_active_analysis("F", "B", fund, bench, benchmark_full=False, min_coverage=0.9)
        assert not res.suppressed and res.active_share is not None
        assert any("partial" in c.lower() or "underestimated" in c.lower() for c in res.caveats)

    def test_as_of_dates_surfaced(self):
        res = aw.compute_active_analysis("F", "B", _rows([("AAPL", 1.0)]), _rows([("AAPL", 1.0)]),
                                         fund_as_of="2024-01-01", benchmark_as_of="2024-01-05")
        assert res.fund_as_of == "2024-01-01" and res.benchmark_as_of == "2024-01-05"
        assert any("as-of differ" in c for c in res.caveats)

    def test_index_fund_self_benchmark_near_zero(self):
        holdings = _rows([("AAPL", 0.3), ("MSFT", 0.3), ("NVDA", 0.4)])
        res = aw.compute_active_analysis("VOO", "VOO", holdings, holdings)
        assert res.active_share == pytest.approx(0.0)   # tracking itself → 0 is correct


class TestFeeDrag:
    def test_closed_form_matches(self):
        # 0.95% vs 0.03%, 10y, $10k → 10000*[(1-.0003)^10 - (1-.0095)^10]
        fd = aw.fee_drag(0.0095, 0.0003, years=10, principal=10_000.0)
        expected = 10_000.0 * ((1 - 0.0003) ** 10 - (1 - 0.0095) ** 10)
        assert fd.cumulative_cost == pytest.approx(expected)
        assert fd.fee_difference == pytest.approx(0.0092)
        assert "Illustration only" in fd.to_dict()["illustration_note"]

    def test_missing_expense_returns_none(self):
        assert aw.fee_drag(None, 0.0003) is None
        assert aw.fee_drag(0.0095, None) is None

    def test_missing_expense_in_analysis_is_na_with_note(self):
        res = aw.compute_active_analysis("F", "B", _rows([("AAPL", 1.0)]), _rows([("AAPL", 1.0)]),
                                         fund_expense=None, benchmark_expense=0.0003)
        assert res.fund_expense is None and res.fee_drag is None
        assert any("expense ratio unavailable" in c for c in res.caveats)
        assert "n/a" in res.summary_line


class TestCompliance:
    def test_summary_line_and_reads_clean(self):
        res = aw.compute_active_analysis("QQQ", "VTI", _rows([("AAPL", 1.0)]), _rows([("AAPL", 0.9)]),
                                         fund_expense=0.002, benchmark_expense=0.0003)
        assert check_compliance(res.summary_line) == []
        for share in (0.05, 0.35, 0.75):
            assert check_compliance(aw.active_share_read(share)) == []
        # no "proposal"/advisory wording anywhere
        text = " ".join(res.caveats) + res.summary_line
        assert "proposal" not in text.lower() and "should" not in text.lower()

    def test_no_advisory_tokens_in_reads(self):
        for share in (0.1, 0.5, 0.9):
            read = aw.active_share_read(share).lower()
            for banned in ("attractive", "avoid", "buy", "opportunity", "proposal"):
                assert banned not in read
