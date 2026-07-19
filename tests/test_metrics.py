"""Concentration & dispersion metric tests (§4) — hand-computed fixtures."""

from __future__ import annotations

import pytest

from fund_analyzer.core import (
    DISPERSION_THRESHOLD,
    FLAG_WIDE_DISPERSION,
    Holding,
    analyze,
    concentration,
    dispersion_ratio,
    evaluate_quote,
)
from fund_gui_logic import effective_n_line, row_marker_ext, whisker_series

from .conftest import FakeProvider, equity_quote


class TestConcentration:
    def test_ten_equal_weights_of_5pct_effective_n_is_10(self):
        # Generalized formula: (Σw)²/Σw² = (0.5)² / (10·0.0025) = 10.
        hhi, eff = concentration([0.05] * 10)
        assert hhi == pytest.approx(0.025)
        assert eff == pytest.approx(10.0)

    def test_concentrated_set(self):
        # weights .4/.1: HHI = .16+.01 = .17; effN = (.5)²/.17 ≈ 1.4706
        hhi, eff = concentration([0.4, 0.1])
        assert hhi == pytest.approx(0.17)
        assert eff == pytest.approx(0.25 / 0.17)

    def test_negative_weights_excluded(self):
        hhi_with, eff_with = concentration([0.4, 0.1, -0.05])
        hhi_without, eff_without = concentration([0.4, 0.1])
        assert hhi_with == pytest.approx(hhi_without)
        assert eff_with == pytest.approx(eff_without)

    def test_empty_and_all_negative_degenerate(self):
        assert concentration([]) == (None, None)
        assert concentration([-0.1, -0.2]) == (None, None)

    def test_single_holding(self):
        hhi, eff = concentration([0.3])
        assert hhi == pytest.approx(0.09)
        assert eff == pytest.approx(1.0)


class TestDispersionRatio:
    def test_hand_computed(self):
        # (150 − 90) / 120 = 0.5
        assert dispersion_ratio(90.0, 150.0, 120.0) == pytest.approx(0.5)

    @pytest.mark.parametrize("low,high,target", [(None, 150.0, 120.0), (90.0, None, 120.0), (90.0, 150.0, None), (90.0, 150.0, 0.0)])
    def test_missing_inputs_none(self, low, high, target):
        assert dispersion_ratio(low, high, target) is None

    def test_flag_threshold_exactly_60pct_does_not_flag(self):
        # dispersion exactly 0.6: low=84, high=156, target=120 → (156−84)/120 = 0.6
        q = evaluate_quote(
            equity_quote("X", price=100.0, target=120.0, target_low=84.0, target_high=156.0)
        )
        assert q.dispersion == pytest.approx(DISPERSION_THRESHOLD)
        assert FLAG_WIDE_DISPERSION not in q.flags

    def test_flag_just_above_threshold(self):
        # (157−84)/120 ≈ 0.6083 > 0.6 → flagged, but stays in the blend
        q = evaluate_quote(
            equity_quote("X", price=100.0, target=120.0, target_low=84.0, target_high=157.0)
        )
        assert FLAG_WIDE_DISPERSION in q.flags
        assert q.upside is not None

    def test_no_bounds_no_flag(self):
        q = evaluate_quote(equity_quote("X", price=100.0, target=120.0))
        assert q.dispersion is None
        assert FLAG_WIDE_DISPERSION not in q.flags


class TestAnalyzeCarriesMetrics:
    def test_report_has_labeled_metrics(self):
        provider = FakeProvider(
            fund_type="ETF",
            holdings=[Holding(f"S{i}", 0.05) for i in range(10)],
            quotes={
                f"S{i}": equity_quote(f"S{i}", price=100.0, target=110.0)
                for i in range(10)
            },
        )
        report = analyze("FAKE", provider, delay=0.0)
        assert report.hhi == pytest.approx(0.025)
        assert report.effective_n == pytest.approx(10.0)
        assert "50.0%" in report.effective_n_basis  # basis names analyzed weight

    def test_report_renders_concentration_with_basis(self):
        from fund_analyzer.report import render_report

        provider = FakeProvider(
            fund_type="ETF",
            holdings=[Holding(f"S{i}", 0.05) for i in range(10)],
            quotes={
                f"S{i}": equity_quote(f"S{i}", price=100.0, target=110.0)
                for i in range(10)
            },
        )
        text = render_report(analyze("FAKE", provider, delay=0.0))
        assert "effective N ≈ 10.0" in text
        assert "over the analyzed 50.0% of the fund" in text

    def test_dispersion_footnote_rendered_when_flagged(self):
        from fund_analyzer.report import render_report

        provider = FakeProvider(
            fund_type="ETF",
            holdings=[Holding("WIDE", 0.30)],
            quotes={
                "WIDE": equity_quote(
                    "WIDE", price=100.0, target=120.0, target_low=60.0, target_high=200.0
                )
            },
        )
        text = render_report(analyze("FAKE", provider, top=1, delay=0.0))
        assert "~" in text
        assert "wide analyst disagreement" in text


class TestGuiHelpers:
    def test_effective_n_line_carries_basis(self):
        line = effective_n_line(14.8, "over the analyzed 63.0% of the fund")
        assert line == "effective N ≈ 14.8 (over the analyzed 63.0% of the fund)"
        assert effective_n_line(None, "x") == ""

    def test_row_marker_ext(self):
        assert row_marker_ext(None, ["non-equity"]) == "•"
        assert row_marker_ext(0.1, ["few-analysts", "wide-dispersion"]) == "†~"
        assert row_marker_ext(0.1, ["suspect"]) == "!"
        assert row_marker_ext(0.1, None) == ""

    def test_whisker_series(self):
        rows_ext = [
            {"symbol": "A", "weight": 0.3, "upside": 0.10, "price": 100.0,
             "target_low": 90.0, "target_high": 130.0, "flags": []},
            {"symbol": "B", "weight": 0.2, "upside": 0.05, "price": 50.0,
             "target_low": None, "target_high": None, "flags": []},
            {"symbol": "CASH", "weight": 0.1, "upside": None, "price": None,
             "target_low": None, "target_high": None, "flags": ["non-equity"]},
        ]
        labels, upsides, weights, whiskers = whisker_series(rows_ext)
        assert labels == ["B", "A"]  # reversed, no-upside row dropped
        assert whiskers[1] == (pytest.approx(-10.0), pytest.approx(30.0))
        assert whiskers[0] is None
