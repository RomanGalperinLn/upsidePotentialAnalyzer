"""Offline tests for fund_gui_logic — no network, no display, no GUI toolkit."""

from __future__ import annotations

import csv
import io
import queue

import pytest

from fund_gui_logic import (
    LOW_COVERAGE_WARNING,
    NOT_A_FUND_MESSAGE,
    RATE_LIMIT_HINT,
    augment_error,
    build_csv_text,
    chart_series,
    coverage_line,
    coverage_of_top_n,
    default_export_name,
    done_message,
    drain_queue,
    error_message,
    fmt_money,
    fmt_upside,
    fmt_weight,
    is_low_coverage,
    looks_rate_limited,
    normalize_input,
    progress_message,
    row_marker,
    status_fetching,
    summary_line,
    write_result_csv,
)


# --- input normalization (§6) ----------------------------------------------


class TestNormalizeInput:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("  $qqq ", "QQQ"),
            ("aapl", "AAPL"),
            ("$VUG", "VUG"),
            ("brk-b", "BRK-B"),
        ],
    )
    def test_clean_tickers(self, raw, expected):
        assert normalize_input(raw) == (expected, None)

    @pytest.mark.parametrize("raw", ["", "   ", "$", "  $  "])
    def test_empty_is_ignored(self, raw):
        assert normalize_input(raw) == (None, None)

    @pytest.mark.parametrize("raw", ["vanguard growth", "WCM Small Cap", "a b"])
    def test_fund_name_rejected(self, raw):
        ticker, error = normalize_input(raw)
        assert ticker is None
        assert error == NOT_A_FUND_MESSAGE


# --- formatting helpers with None (§5) -------------------------------------


class TestFormatting:
    def test_weight(self):
        assert fmt_weight(0.0758) == "7.58%"
        assert fmt_weight(0.30) == "30.00%"
        assert fmt_weight(None) == "—"

    def test_money(self):
        assert fmt_money(202.81) == "202.81"
        assert fmt_money(1550.0) == "1,550.00"
        assert fmt_money(None) == "—"

    def test_upside(self):
        assert fmt_upside(0.45) == "+45.0%"
        assert fmt_upside(-0.026) == "-2.6%"
        assert fmt_upside(0.0) == "+0.0%"
        assert fmt_upside(None) == "n/a"

    def test_marker(self):
        assert row_marker(None) == "•"
        assert row_marker(0.1) == ""
        assert row_marker(-0.1) == ""

    def test_status_fetching(self):
        assert status_fetching(3, 10, "NVDA") == "Fetching NVDA (3/10)…"


# --- coverage conversion (§3), incl. top_n_weight == 0 ---------------------


class TestCoverageConversion:
    def test_fraction_of_top_n(self):
        # coverage is fund-fraction; top_n_weight is fund-fraction.
        assert coverage_of_top_n(0.449, 0.449) == pytest.approx(1.0)
        assert coverage_of_top_n(0.30, 0.60) == pytest.approx(0.5)

    def test_zero_top_n_weight_is_none(self):
        assert coverage_of_top_n(0.0, 0.0) is None
        assert coverage_of_top_n(0.5, 0.0) is None

    def test_negative_top_n_weight_is_none(self):
        assert coverage_of_top_n(0.1, -0.2) is None


# --- low-coverage threshold at exactly 60% (§3, §11.5) ---------------------


class TestLowCoverageThreshold:
    def test_exactly_60_percent_does_not_warn(self):
        b = coverage_of_top_n(0.60, 1.0)  # exactly 0.60
        assert b == pytest.approx(0.60)
        assert is_low_coverage(b) is False

    def test_just_below_60_warns(self):
        assert is_low_coverage(coverage_of_top_n(0.599, 1.0)) is True

    def test_just_above_60_does_not_warn(self):
        assert is_low_coverage(coverage_of_top_n(0.601, 1.0)) is False

    def test_none_does_not_warn(self):
        assert is_low_coverage(None) is False


# --- summary / coverage lines ----------------------------------------------


class TestSummaryLines:
    def test_summary_with_value(self):
        assert summary_line("QQQ", 0.30) == "QQQ · blended upside +30.0%"

    def test_summary_na(self):
        assert summary_line("BND", None) == "BND · blended upside n/a"

    def test_coverage_line_contains_pieces(self):
        line = coverage_line(3, 0.452, 0.9)
        assert "Top 3 holdings = 45.2% of fund" in line
        assert "cover 90.0% of top-3 weight" in line
        assert "• = no target (excluded from blend)" in line

    def test_coverage_line_b_none(self):
        assert "cover n/a of top-2 weight" in coverage_line(2, 0.0, None)


# --- error-text handling (§6) ----------------------------------------------


class TestErrorText:
    @pytest.mark.parametrize(
        "text",
        ["HTTP Error 429: Too Many Requests", "401 Unauthorized", "got a 403 back"],
    )
    def test_block_codes_detected(self, text):
        assert looks_rate_limited(text) is True

    @pytest.mark.parametrize(
        "text",
        [
            "No holdings data for 'ZZZ'.",
            "404 Client Error for url: .../quoteSummary/4013.T",  # symbol digits
            "'AAPL' is a stock, not a fund.",
        ],
    )
    def test_non_blocks_not_detected(self, text):
        assert looks_rate_limited(text) is False

    def test_augment_appends_hint_once(self):
        out = augment_error("HTTP Error 429: Too Many Requests")
        assert RATE_LIMIT_HINT in out
        assert augment_error(out).count(RATE_LIMIT_HINT) == 1  # idempotent

    def test_augment_leaves_plain_errors(self):
        assert augment_error("No holdings for 'ZZZ'.") == "No holdings for 'ZZZ'."

    def test_augment_empty(self):
        assert augment_error("") == "Something went wrong."


# --- chart data prep (§5) --------------------------------------------------


class TestChartSeries:
    def test_filters_none_and_reverses_to_heaviest_on_top(self):
        rows = [
            ("AAA", 0.30, 100.0, 110.0, 0.10),
            ("BBB", 0.20, 50.0, None, None),   # no target -> excluded
            ("CCC", 0.10, 20.0, 25.0, 0.25),
        ]
        labels, upsides, weights = chart_series(rows)
        # BBB dropped; delivered order reversed so heaviest (AAA) plots last.
        assert labels == ["CCC", "AAA"]
        assert upsides == pytest.approx([25.0, 10.0])
        assert weights == pytest.approx([10.0, 30.0])

    def test_all_missing_yields_empty(self):
        rows = [("AAA", 0.3, None, None, None)]
        assert chart_series(rows) == ([], [], [])


# --- CSV export incl. metadata rows (§8) -----------------------------------


def _sample_result() -> dict:
    return {
        "fund": "QQQ",
        "rows": [
            ("NVDA", 0.0758, 202.81, 294.0, 0.45),
            ("CASH", 0.012, None, None, None),
        ],
        "blended_upside": 0.30,
        "coverage": 0.449,
        "top_n_weight": 0.449,
    }


class TestCsvExport:
    def test_default_name(self):
        assert default_export_name("QQQ") == "QQQ_upside.csv"

    def test_layout_header_rows_blank_metadata(self):
        text = build_csv_text(_sample_result())
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0] == ["symbol", "weight", "price", "target", "upside"]
        assert rows[1] == ["NVDA", "0.0758", "202.81", "294.0", "0.45"]
        # None fields serialize to empty strings (raw, not display glyphs).
        assert rows[2] == ["CASH", "0.012", "", "", ""]
        assert rows[3] == []  # blank separator line
        assert rows[4] == ["blended_upside", "0.3"]
        assert rows[5] == ["coverage_of_fund", "0.449"]
        assert rows[6] == ["top_n_weight_of_fund", "0.449"]

    def test_none_blended_metadata_empty(self):
        result = _sample_result()
        result["blended_upside"] = None
        rows = list(csv.reader(io.StringIO(build_csv_text(result))))
        blended = next(r for r in rows if r and r[0] == "blended_upside")
        assert blended == ["blended_upside", ""]

    def test_write_to_file(self, tmp_path):
        path = tmp_path / "QQQ_upside.csv"
        write_result_csv(_sample_result(), str(path))
        assert path.read_text(encoding="utf-8").startswith("symbol,weight,price")


# --- worker→UI queue protocol + run-id staleness (§4) ----------------------


class FakeSink:
    """Records sink callbacks in order for assertions."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def on_progress(self, i, n, symbol):
        self.events.append(("progress", i, n, symbol))

    def on_done(self, result):
        self.events.append(("done", result))

    def on_error(self, message):
        self.events.append(("error", message))


class TestDrainQueue:
    def test_messages_dispatched_in_order(self):
        q: queue.Queue = queue.Queue()
        q.put(progress_message(1, 1, 3, "AAA"))
        q.put(progress_message(1, 2, 3, "BBB"))
        q.put(done_message(1, {"fund": "QQQ"}))
        sink = FakeSink()
        drain_queue(q.get_nowait, sink, current_run_id=1)
        assert sink.events == [
            ("progress", 1, 3, "AAA"),
            ("progress", 2, 3, "BBB"),
            ("done", {"fund": "QQQ"}),
        ]

    def test_stale_run_messages_dropped(self):
        # A superseded run (id 1) must never repaint over the current run (2).
        q: queue.Queue = queue.Queue()
        q.put(progress_message(1, 5, 10, "STALE"))
        q.put(done_message(1, {"fund": "OLD"}))
        q.put(done_message(2, {"fund": "NEW"}))
        sink = FakeSink()
        drain_queue(q.get_nowait, sink, current_run_id=2)
        assert sink.events == [("done", {"fund": "NEW"})]

    def test_interleaved_keeps_only_current(self):
        q: queue.Queue = queue.Queue()
        q.put(progress_message(2, 1, 3, "NEW1"))
        q.put(progress_message(1, 9, 9, "OLD"))  # stale, dropped
        q.put(progress_message(2, 2, 3, "NEW2"))
        sink = FakeSink()
        drain_queue(q.get_nowait, sink, current_run_id=2)
        assert sink.events == [
            ("progress", 1, 3, "NEW1"),
            ("progress", 2, 3, "NEW2"),
        ]

    def test_error_dispatched(self):
        q: queue.Queue = queue.Queue()
        q.put(error_message(1, "boom"))
        sink = FakeSink()
        drain_queue(q.get_nowait, sink, current_run_id=1)
        assert sink.events == [("error", "boom")]

    def test_empty_queue_no_events(self):
        q: queue.Queue = queue.Queue()
        sink = FakeSink()
        drain_queue(q.get_nowait, sink, current_run_id=1)
        assert sink.events == []

    def test_warning_constant_wired(self):
        # Guard against an accidental edit to the verbatim warning text.
        assert "unreliable" in LOW_COVERAGE_WARNING
