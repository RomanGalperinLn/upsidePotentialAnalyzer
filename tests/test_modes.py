"""Upside-mode tests (§5): plumbing, valuation math, straddle arithmetic."""

from __future__ import annotations

import pytest

from fund_analyzer.core import (
    CAVEAT_ANALYST,
    CAVEAT_IMPLIED,
    CAVEAT_VALUATION,
    AnalystMode,
    Holding,
    HoldingRow,
    ImpliedMoveMode,
    UpsideQuote,
    ValuationMode,
    analyze,
    effective_pe,
    evaluate_quote,
    option_mid,
    straddle_expected_move,
)
from fund_gui_logic import mode_caveat_text, mode_chart_series, mode_summary_line

from .conftest import FakeProvider, equity_quote


def _row(symbol, weight, quote) -> HoldingRow:
    return HoldingRow(Holding(symbol, weight), evaluate_quote(quote))


def _pe_quote(symbol, price, target, pe, sector, forward=None):
    q = equity_quote(symbol, price=price, target=target)
    q.trailing_pe = pe
    q.forward_pe = forward
    q.sector = sector
    return q


class TestAnalystMode:
    def test_matches_v1_blend(self):
        rows = [
            _row("A", 0.4, equity_quote("A", price=100.0, target=110.0)),
            _row("B", 0.3, UpsideQuote(symbol="B")),  # no data
            _row("C", 0.3, equity_quote("C", price=100.0, target=120.0)),
        ]
        result = AnalystMode().compute(rows)
        assert result.blended == pytest.approx(0.10 / 0.7)
        assert result.covered_weight == pytest.approx(0.7)
        assert result.directional is True
        assert result.caveat == CAVEAT_ANALYST


class TestValuationMode:
    def _rows(self):
        # Tech sector: PEs 20, 30, 40 → median 30. Energy: only 2 names → n/a.
        return [
            _row("T1", 0.20, _pe_quote("T1", 100, 110, 20.0, "Tech")),
            _row("T2", 0.20, _pe_quote("T2", 100, 110, 30.0, "Tech")),
            _row("T3", 0.10, _pe_quote("T3", 100, 110, 40.0, "Tech")),
            _row("E1", 0.10, _pe_quote("E1", 100, 110, 10.0, "Energy")),
            _row("E2", 0.10, _pe_quote("E2", 100, 110, 12.0, "Energy")),
            _row("CASH", 0.05, UpsideQuote(symbol="CASH")),
        ]

    def test_sector_median_scores_hand_computed(self):
        result = ValuationMode().compute(self._rows())
        # T1: 30/20 − 1 = +0.50 (cheap); T2: 0; T3: 30/40 − 1 = −0.25 (rich)
        assert result.per_holding["T1"] == pytest.approx(0.50)
        assert result.per_holding["T2"] == pytest.approx(0.0)
        assert result.per_holding["T3"] == pytest.approx(-0.25)
        # blended over tech only: (.2·.5 + .2·0 + .1·(−.25)) / .5 = 0.075/0.5
        assert result.blended == pytest.approx(0.15)
        assert result.covered_weight == pytest.approx(0.5)
        assert result.caveat == CAVEAT_VALUATION

    def test_sector_with_fewer_than_3_peers_is_na(self):
        result = ValuationMode().compute(self._rows())
        assert result.per_holding["E1"] is None  # no median of two
        assert result.per_holding["E2"] is None
        assert "Energy" not in result.extra["sector_medians"]

    def test_negative_or_absent_pe_na_with_forward_fallback(self):
        rows = [
            _row("A", 0.2, _pe_quote("A", 100, 110, None, "Tech", forward=25.0)),
            _row("B", 0.2, _pe_quote("B", 100, 110, 30.0, "Tech")),
            _row("C", 0.2, _pe_quote("C", 100, 110, 35.0, "Tech")),
            _row("D", 0.2, _pe_quote("D", 100, 110, None, "Tech")),  # no earnings
        ]
        result = ValuationMode().compute(rows)
        assert result.per_holding["A"] is not None  # forward PE used
        assert result.per_holding["D"] is None
        assert effective_pe(rows[0].quote) == pytest.approx(25.0)

    def test_no_sector_data_all_na(self):
        rows = [_row("A", 0.5, _pe_quote("A", 100, 110, 20.0, None))]
        result = ValuationMode().compute(rows)
        assert result.blended is None


class TestImpliedMode:
    def test_blend_and_horizons(self):
        r1 = _row("A", 0.3, equity_quote("A", price=100.0, target=110.0))
        r1.quote.expected_move, r1.quote.expected_move_expiry = 0.06, "2026-08-21"
        r2 = _row("B", 0.1, equity_quote("B", price=50.0, target=60.0))  # no chain
        result = ImpliedMoveMode().compute([r1, r2])
        assert result.directional is False
        assert result.blended == pytest.approx(0.06)
        assert result.covered_weight == pytest.approx(0.3)
        assert result.extra["horizons"] == {"A": "2026-08-21"}
        assert result.caveat == CAVEAT_IMPLIED


class TestStraddleArithmetic:
    def test_mid_from_live_market(self):
        assert option_mid(2.0, 2.4, 5.0) == pytest.approx(2.2)

    def test_zero_bid_falls_back_to_last(self):
        assert option_mid(0.0, 2.4, 1.9) == pytest.approx(1.9)

    def test_dead_quote_none(self):
        assert option_mid(0.0, 0.0, 0.0) is None
        assert option_mid(None, None, None) is None

    def test_expected_move_hand_computed(self):
        # call 2.2 + put 1.8 = 4.0 on spot 100 → ±4%
        assert straddle_expected_move(2.2, 1.8, 100.0) == pytest.approx(0.04)

    def test_expected_move_requires_all_inputs(self):
        assert straddle_expected_move(None, 1.8, 100.0) is None
        assert straddle_expected_move(2.2, 1.8, 0.0) is None


class _ImpliedFakeProvider(FakeProvider):
    """FakeProvider with an expected-move surface."""

    moves: dict[str, tuple[float, str]] = {}

    def get_expected_move(self, symbol):
        return self.moves.get(symbol)


class TestAnalyzeModePlumbing:
    def _provider(self):
        provider = _ImpliedFakeProvider(
            fund_type="ETF",
            holdings=[Holding("AAA", 0.30), Holding("BBB", 0.20), Holding("CCC", 0.10)],
            quotes={
                "AAA": _pe_quote("AAA", 100.0, 110.0, 20.0, "Tech"),
                "BBB": _pe_quote("BBB", 50.0, 60.0, 30.0, "Tech"),
                "CCC": _pe_quote("CCC", 80.0, 96.0, 40.0, "Tech"),
            },
        )
        provider.moves = {"AAA": (0.05, "2026-08-21"), "FUND": (0.03, "2026-08-21")}
        return provider

    def test_analyst_and_valuation_always_computed(self):
        report = analyze("FUND", self._provider(), delay=0.0)
        assert set(report.modes) == {"analyst", "valuation"}
        assert report.modes["analyst"].blended == pytest.approx(
            report.blended_upside
        )

    def test_implied_only_when_requested(self):
        report = analyze("FUND", self._provider(), delay=0.0, fetch_implied=True)
        assert "implied_move" in report.modes
        assert report.modes["implied_move"].per_holding["AAA"] == pytest.approx(0.05)
        assert report.fund_implied_move == (0.03, "2026-08-21")

    def test_provider_without_expected_move_degrades(self):
        provider = FakeProvider(
            fund_type="ETF",
            holdings=[Holding("AAA", 0.30)],
            quotes={"AAA": equity_quote("AAA", price=100.0, target=110.0)},
        )
        report = analyze("FUND", provider, delay=0.0, fetch_implied=True)
        assert report.modes["implied_move"].blended is None
        assert report.fund_implied_move is None

    def test_modes_never_averaged(self):
        report = analyze("FUND", self._provider(), delay=0.0, fetch_implied=True)
        analyst = report.modes["analyst"].blended
        valuation = report.modes["valuation"].blended
        implied = report.modes["implied_move"].blended
        # Three genuinely different figures from three methodologies.
        assert len({round(x, 6) for x in (analyst, valuation, implied)}) == 3

    def test_caveats_reach_cli_report(self):
        from fund_analyzer.report import render_report

        report = analyze("FUND", self._provider(), delay=0.0, fetch_implied=True)
        val_text = render_report(report, mode="valuation")
        assert CAVEAT_VALUATION in val_text
        imp_text = render_report(report, mode="implied_move")
        assert CAVEAT_IMPLIED in imp_text
        assert "Fund's own options imply ±3.0%" in imp_text


class TestModeGuiHelpers:
    def test_caveats_verbatim(self):
        assert CAVEAT_VALUATION in mode_caveat_text(
            {"key": "valuation", "caveat": CAVEAT_VALUATION}
        )
        assert "may lag by weeks or months" in mode_caveat_text(
            {"key": "implied_move", "caveat": CAVEAT_IMPLIED}
        )

    def test_summary_lines(self):
        assert "sector-relative valuation +15.0%" in mode_summary_line(
            "QQQ", {"key": "valuation", "blended": 0.15, "directional": True}, None
        )
        text = mode_summary_line(
            "QQQ",
            {"key": "implied_move", "blended": 0.081, "directional": False},
            {"move": 0.068, "expiry": "2026-08-21"},
        )
        assert "±8.1%" in text
        assert "fund's own options imply ±6.8% by 2026-08-21" in text

    def test_chart_series_drops_na_and_reverses(self):
        rows = [("A", 0.3, None, None, None), ("B", 0.2, None, None, None)]
        labels, values = mode_chart_series(rows, {"A": 0.5, "B": None})
        assert labels == ["A"] and values == pytest.approx([50.0])


class TestYahooExpectedMove:
    def test_picks_first_expiry_at_least_25_days_out(self):
        import datetime as dt

        from fund_analyzer.providers.yahoo import YahooProvider

        today = dt.date.today()
        near = (today + dt.timedelta(days=7)).strftime("%Y-%m-%d")
        good = (today + dt.timedelta(days=32)).strftime("%Y-%m-%d")
        far = (today + dt.timedelta(days=60)).strftime("%Y-%m-%d")

        class FakeTicker:
            options = (near, good, far)

        provider = YahooProvider()
        assert provider._pick_expiry(FakeTicker()) == good

    def test_no_usable_expiry_none(self):
        import datetime as dt

        from fund_analyzer.providers.yahoo import YahooProvider

        near = (dt.date.today() + dt.timedelta(days=5)).strftime("%Y-%m-%d")

        class FakeTicker:
            options = (near,)

        assert YahooProvider()._pick_expiry(FakeTicker()) is None

    def test_unoptionable_none(self):
        from fund_analyzer.providers.yahoo import YahooProvider

        class FakeTicker:
            options = ()

        assert YahooProvider()._pick_expiry(FakeTicker()) is None
