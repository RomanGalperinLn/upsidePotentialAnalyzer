"""Tests for rendering and JSON/CSV export."""

from __future__ import annotations

import csv
import json

import pytest

from fund_analyzer.core import Holding, analyze
from fund_analyzer.report import (
    DISCLAIMER,
    STALENESS_NOTE,
    render_report,
    render_table,
    to_dict,
    write_csv,
    write_json,
)

from .conftest import FakeProvider, equity_quote


def _full_provider() -> FakeProvider:
    return FakeProvider(
        fund_type="ETF",
        holdings=[
            Holding("AAA", 0.30, "Alpha Corp"),
            Holding("BBB", 0.20, "Beta Corp"),
            Holding("SUS", 0.15, "Suspect Corp"),
            Holding("USD", 0.10, "US Dollar"),
        ],
        quotes={
            "AAA": equity_quote(
                "AAA", price=100.0, target=110.0, target_low=90.0, target_high=130.0
            ),
            "BBB": equity_quote("BBB", price=50.0, target=60.0, n_analysts=2),
            "SUS": equity_quote("SUS", price=10.0, target=90.0),  # ratio 9 → suspect
        },
    )


@pytest.fixture
def sample_report():
    return analyze("FAKE", _full_provider(), delay=0.0)


class TestRenderReport:
    def test_table_has_all_rows_sorted_by_weight(self, sample_report):
        table = render_table(sample_report)
        lines = [line for line in table.splitlines()[2:]]
        symbols = [line.split()[0] for line in lines]
        assert symbols == ["AAA", "BBB", "SUS", "USD"]

    def test_table_sorts_rows_delivered_out_of_order(self):
        # Holdings arrive in non-descending order: the renderer must sort.
        provider = FakeProvider(
            fund_type="ETF",
            holdings=[Holding("LOW", 0.05), Holding("HIGH", 0.30), Holding("MID", 0.10)],
            quotes={
                "LOW": equity_quote("LOW", price=10.0, target=11.0),
                "HIGH": equity_quote("HIGH", price=10.0, target=12.0),
                "MID": equity_quote("MID", price=10.0, target=13.0),
            },
        )
        table = render_table(analyze("FAKE", provider, delay=0.0))
        symbols = [line.split()[0] for line in table.splitlines()[2:]]
        assert symbols == ["HIGH", "MID", "LOW"]

    def test_non_equity_row_shows_na(self, sample_report):
        table = render_table(sample_report)
        usd_line = next(l for l in table.splitlines() if l.startswith("USD"))
        assert "n/a" in usd_line
        assert "—" in usd_line

    def test_flag_markers_present(self, sample_report):
        table = render_table(sample_report)
        assert "†" in next(l for l in table.splitlines() if l.startswith("BBB"))
        assert "!" in next(l for l in table.splitlines() if l.startswith("SUS"))

    def test_full_report_sections(self, sample_report):
        text = render_report(sample_report)
        assert "Blended upside" in text
        assert "Blended analyst range" in text
        assert "Coverage:" in text
        assert "not analyzed" in text
        assert "fewer than 3 analysts" in text
        assert "excluded from the blend" in text
        assert DISCLAIMER in text
        assert STALENESS_NOTE in text
        assert "median" in text

    def test_as_of_date_printed_when_provider_has_one(self):
        provider = _full_provider()
        provider.as_of = "2026-03-31"
        text = render_report(analyze("FAKE", provider, delay=0.0))
        assert "Holdings as of 2026-03-31." in text
        assert STALENESS_NOTE not in text

    def test_low_coverage_warning_rendered(self):
        provider = FakeProvider(
            holdings=[Holding("AAA", 0.10), Holding("CASH", 0.50)],
            quotes={"AAA": equity_quote("AAA", price=100.0, target=110.0)},
        )
        text = render_report(analyze("FAKE", provider, delay=0.0))
        assert "⚠" in text
        assert "unreliable" in text


class TestExports:
    def test_json_roundtrip(self, sample_report, tmp_path):
        path = tmp_path / "out.json"
        write_json(sample_report, path)
        data = json.loads(path.read_text())
        assert data["fund"] == "FAKE"
        assert data["blended_upside"] == pytest.approx(
            sample_report.blended_upside
        )
        assert len(data["holdings"]) == 4
        suspect = next(h for h in data["holdings"] if h["symbol"] == "SUS")
        assert suspect["in_blend"] is False
        assert "suspect" in suspect["flags"]
        assert DISCLAIMER in data["caveats"]

    def test_csv_roundtrip(self, sample_report, tmp_path):
        path = tmp_path / "out.csv"
        write_csv(sample_report, path)
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert [r["symbol"] for r in rows] == ["AAA", "BBB", "SUS", "USD"]
        assert float(rows[0]["upside"]) == pytest.approx(0.10)
        assert rows[3]["upside"] == ""  # non-equity has no upside
        assert rows[2]["flags"] == "suspect"

    def test_dict_coverage_fields(self, sample_report):
        data = to_dict(sample_report)
        assert data["top_n_weight"] == pytest.approx(0.75)
        assert data["covered_weight"] == pytest.approx(0.50)
        assert data["coverage_of_top_n"] == pytest.approx(0.50 / 0.75)
        assert data["low_coverage"] is False
