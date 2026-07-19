"""Fund-overlap tests (§2): math properties, identity rules, engine + CLI."""

from __future__ import annotations

import pytest

from fund_analyzer.core import (
    Holding,
    canonical_symbol,
    compute_overlap,
    holdings_weight_map,
    overlap_depth_caveat,
)
from fund_analyzer.engine import compare_funds
from fund_analyzer.providers.base import HoldingsResult
from fund_gui_logic import compare_chart_series, overlap_headline


def _map(**weights: float) -> dict[str, float]:
    return dict(weights)


class TestCanonicalSymbol:
    def test_dot_dash_unified(self):
        assert canonical_symbol("BRK.B") == canonical_symbol("BRK-B") == "BRK-B"

    def test_case_and_whitespace(self):
        assert canonical_symbol(" nvda ") == "NVDA"

    def test_share_classes_stay_distinct(self):
        assert canonical_symbol("GOOG") != canonical_symbol("GOOGL")


class TestComputeOverlap:
    def test_hand_computed(self):
        # shared: A (min .05,.03=.03) + B (min .02,.04=.02) = .05
        result = compute_overlap(
            "X", _map(A=0.05, B=0.02, C=0.10), "Y", _map(A=0.03, B=0.04, D=0.20)
        )
        assert result.weighted_overlap == pytest.approx(0.05)
        assert result.n_shared == 2
        assert [s.symbol for s in result.shared] == ["A", "B"]  # by contribution

    def test_symmetry(self):
        map_a = _map(A=0.05, B=0.02, C=0.10)
        map_b = _map(A=0.03, B=0.04, D=0.20)
        ab = compute_overlap("X", map_a, "Y", map_b)
        ba = compute_overlap("Y", map_b, "X", map_a)
        assert ab.weighted_overlap == pytest.approx(ba.weighted_overlap)
        assert ab.n_shared == ba.n_shared

    def test_self_overlap_equals_full_positive_weight(self):
        map_x = _map(A=0.5, B=0.3, NEG=-0.02)
        result = compute_overlap("X", map_x, "X2", dict(map_x))
        assert result.weighted_overlap == pytest.approx(0.8)  # Σ positive weights

    def test_disjoint_funds_zero(self):
        result = compute_overlap("X", _map(A=0.5), "Y", _map(B=0.5))
        assert result.weighted_overlap == 0.0
        assert result.n_shared == 0

    def test_share_classes_not_merged(self):
        # X holds GOOGL, Y holds GOOG — different lines, zero overlap.
        result = compute_overlap("X", _map(GOOGL=0.03), "Y", _map(GOOG=0.03))
        assert result.weighted_overlap == 0.0

    def test_negative_weight_never_contributes(self):
        result = compute_overlap("X", _map(A=-0.05), "Y", _map(A=0.05))
        assert result.weighted_overlap == 0.0

    def test_weight_map_canonicalizes_and_sums(self):
        holdings = [Holding("BRK.B", 0.01), Holding("BRK-B", 0.02), Holding(" NVDA ", 0.05)]
        weights = holdings_weight_map(holdings)
        assert weights["BRK-B"] == pytest.approx(0.03)
        assert weights["NVDA"] == pytest.approx(0.05)


class TestDepthCaveat:
    def test_both_full_no_caveat(self):
        assert overlap_depth_caveat(True, True, "A", "B") is None

    def test_asymmetric_names_both_depths(self):
        caveat = overlap_depth_caveat(False, True, "QQQ", "IVV")
        assert caveat is not None
        assert "QQQ: top-10" in caveat and "IVV: full" in caveat
        assert "true overlap is likely higher" in caveat


class _StaticSource:
    name = "issuer"

    def __init__(self, registry: dict[str, HoldingsResult]):
        self._registry = registry

    def covers(self, ticker: str) -> bool:
        return ticker in self._registry

    def fetch(self, ticker: str) -> HoldingsResult | None:
        return self._registry.get(ticker)


def _holdings_result(symbols: dict[str, float], full: bool = True) -> HoldingsResult:
    return HoldingsResult(
        holdings=[Holding(s, w) for s, w in symbols.items()],
        source="issuer file (test)" if full else "Yahoo top-10",
        full=full,
        as_of="2026-07-17" if full else None,
    )


class TestCompareFunds:
    def _chain(self):
        return [
            _StaticSource(
                {
                    "AAA": _holdings_result({"NVDA": 0.08, "AAPL": 0.07, "BRK.B": 0.02}),
                    "BBB": _holdings_result({"NVDA": 0.05, "BRK-B": 0.04, "XOM": 0.03}),
                    "TOPTEN": _holdings_result({"NVDA": 0.09}, full=False),
                }
            )
        ]

    def test_compare_end_to_end(self):
        result = compare_funds("aaa", "bbb", holdings_chain=self._chain())
        # NVDA min(.08,.05)=.05 + BRK min(.02,.04)=.02 → 0.07
        assert result["weighted_overlap"] == pytest.approx(0.07)
        assert result["n_shared"] == 2
        assert result["depth_caveat"] is None
        assert result["shared"][0][0] == "NVDA"

    def test_depth_asymmetry_caveat_present(self):
        result = compare_funds("AAA", "TOPTEN", holdings_chain=self._chain())
        assert result["depth_caveat"] is not None
        assert "TOPTEN: top-10" in result["depth_caveat"]

    def test_same_ticker_rejected(self):
        with pytest.raises(ValueError, match="two different fund"):
            compare_funds("QQQ", "qqq", holdings_chain=self._chain())

    def test_fund_name_rejected(self):
        with pytest.raises(ValueError, match="not a fund name"):
            compare_funds("vanguard growth", "QQQ", holdings_chain=self._chain())


class TestCompareDisplayHelpers:
    def test_headline(self):
        text = overlap_headline(
            {"fund_a": "QQQ", "fund_b": "VUG", "weighted_overlap": 0.624, "n_shared": 214}
        )
        assert text == (
            "QQQ and VUG share 62.4% of portfolio weight across 214 common holdings"
        )

    def test_chart_series_top_n_reversed(self):
        shared = [(f"S{i}", 0.05 - i * 0.001, 0.04, 0.03) for i in range(20)]
        labels, wa, wb, part = compare_chart_series(shared, top_n=15)
        assert len(labels) == 15
        assert labels[-1] == "S0"  # biggest contribution plots on top
        assert wa[-1] == pytest.approx(5.0)


class TestOverlapCli:
    def test_cli_overlap_matches_engine(self, capsys, monkeypatch):
        import fund_analyzer.__main__ as cli

        chain_result = {
            "fund_a": "QQQ", "fund_b": "VUG", "weighted_overlap": 0.624,
            "n_shared": 2, "shared": [("NVDA", 0.08, 0.07, 0.07), ("AAPL", 0.06, 0.05, 0.05)],
            "weight_a": 1.0, "weight_b": 1.0,
            "source_a": "issuer file (test)", "source_b": "issuer file (test)",
            "full_a": True, "full_b": True, "as_of_a": None, "as_of_b": None,
            "depth_caveat": None, "warnings": [],
            "methodology_note": "Symbols matched after dot/dash canonicalization",
        }
        import fund_analyzer.engine as engine_mod

        monkeypatch.setattr(engine_mod, "compare_funds", lambda a, b: chain_result)
        assert cli.main(["overlap", "QQQ", "VUG"]) == 0
        out = capsys.readouterr().out
        assert "QQQ and VUG share 62.4% of portfolio weight" in out
        assert "NVDA" in out

    def test_cli_overlap_requires_two_funds(self, capsys):
        import fund_analyzer.__main__ as cli

        with pytest.raises(SystemExit):
            cli.main(["overlap", "QQQ"])  # argparse enforces exactly two
