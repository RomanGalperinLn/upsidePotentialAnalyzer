"""Phase 7 tests (§12.7) — fund look-through / true underlying exposure."""

from __future__ import annotations

import pytest

from fund_analyzer import portfolio_lookthrough as lt
from fund_analyzer.core import compute_overlap


def _h(pairs):
    return [{"symbol": s, "weight": w} for s, w in pairs]


class TestCombinedExposure:
    def test_direct_plus_via_funds_sums(self):
        # 15% direct AAPL, 50% QQQ (AAPL 8%, MSFT 8%), 35% VOO (AAPL 6%, MSFT 6%)
        pos = {"AAPL": 0.15, "QQQ": 0.50, "VOO": 0.35}
        funds = {
            "QQQ": _h([("AAPL", 0.5), ("MSFT", 0.5)]),
            "VOO": _h([("AAPL", 0.4), ("MSFT", 0.6)]),
        }
        res = lt.look_through(pos, funds, full_coverage={"QQQ": True, "VOO": True})
        by = {e.symbol: e for e in res.exposures}
        # AAPL = 0.15 direct + 0.50*0.5 via QQQ + 0.35*0.4 via VOO = 0.15+0.25+0.14 = 0.54
        assert by["AAPL"].total_weight == pytest.approx(0.15 + 0.25 + 0.14)
        # MSFT = 0.50*0.5 + 0.35*0.6 = 0.25 + 0.21 = 0.46
        assert by["MSFT"].total_weight == pytest.approx(0.25 + 0.21)
        # total exposure conserves the invested weight (both funds fully covered)
        assert sum(e.total_weight for e in res.exposures) == pytest.approx(1.0)
        # AAPL breakdown lists three sources
        assert {s.source for s in by["AAPL"].sources} == {"direct", "QQQ", "VOO"}

    def test_describe_string(self):
        res = lt.look_through({"AAPL": 0.2, "QQQ": 0.8},
                              {"QQQ": _h([("AAPL", 0.5), ("MSFT", 0.5)])})
        aapl = next(e for e in res.exposures if e.symbol == "AAPL")
        text = aapl.describe()
        assert "AAPL" in text and "direct" in text and "via QQQ" in text


class TestPairwiseOverlap:
    def test_matches_v2_overlap_math(self):
        funds = {
            "QQQ": _h([("AAPL", 0.5), ("MSFT", 0.3), ("NVDA", 0.2)]),
            "VGT": _h([("AAPL", 0.4), ("MSFT", 0.4), ("AVGO", 0.2)]),
        }
        res = lt.look_through({"QQQ": 0.5, "VGT": 0.5}, funds)
        assert len(res.pairwise_overlap) == 1
        pair = res.pairwise_overlap[0]
        # compute the reference directly with the v2 function
        ref = compute_overlap("QQQ", {"AAPL": 0.5, "MSFT": 0.3, "NVDA": 0.2},
                              "VGT", {"AAPL": 0.4, "MSFT": 0.4, "AVGO": 0.2})
        assert pair["weighted_overlap"] == pytest.approx(ref.weighted_overlap)
        assert pair["n_shared"] == ref.n_shared == 2   # AAPL, MSFT


class TestEffectiveN:
    def test_line_item_vs_look_through_gap(self):
        # Two broad funds → 2 line items, but hundreds of underlying names.
        big_a = _h([(f"A{i}", 1.0 / 100) for i in range(100)])
        big_b = _h([(f"B{i}", 1.0 / 100) for i in range(100)])   # disjoint names
        res = lt.look_through({"FUNDA": 0.5, "FUNDB": 0.5}, {"FUNDA": big_a, "FUNDB": big_b})
        # line-item effective-N ≈ 2 (two equal funds)
        assert res.line_item_effective_n == pytest.approx(2.0, abs=1e-6)
        # look-through effective-N ≈ 200 (200 equal underlying names)
        assert res.look_through_effective_n == pytest.approx(200.0, rel=0.01)
        assert res.diversification_gap > 100          # the illusion, quantified


class TestPartialCoverage:
    def test_top10_coverage_creates_unmapped_and_discloses(self):
        # a fund whose provided holdings cover only 60% (top-10 slice)
        partial = _h([(f"H{i}", 0.06) for i in range(10)])   # sums to 0.60
        res = lt.look_through({"FUND": 1.0}, {"FUND": partial},
                              full_coverage={"FUND": False})
        assert res.coverage["FUND"] == "top-10"
        # uncovered 40% of the 100% position → unmapped 0.40
        assert res.unmapped_weight == pytest.approx(0.40)
        assert any("top-10" in w for w in res.warnings)

    def test_full_coverage_no_unmapped(self):
        full = _h([("AAA", 0.5), ("BBB", 0.5)])
        res = lt.look_through({"FUND": 1.0}, {"FUND": full}, full_coverage={"FUND": True})
        assert res.unmapped_weight == pytest.approx(0.0)
        assert res.coverage["FUND"] == "full"


class TestSectorAllocation:
    def test_sector_allocation_from_underlying(self):
        pos = {"QQQ": 0.6, "XLE": 0.4}
        funds = {
            "QQQ": _h([("AAPL", 0.5), ("MSFT", 0.5)]),
            "XLE": _h([("XOM", 0.5), ("CVX", 0.5)]),
        }
        sectors = {"AAPL": "Technology", "MSFT": "Technology", "XOM": "Energy", "CVX": "Energy"}
        res = lt.look_through(pos, funds, sector_by_symbol=sectors)
        # Technology = 0.6, Energy = 0.4 (normalized over known sectors)
        assert res.sector_allocation["Technology"] == pytest.approx(0.6)
        assert res.sector_allocation["Energy"] == pytest.approx(0.4)
