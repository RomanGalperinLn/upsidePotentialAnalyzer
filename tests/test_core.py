"""Unit tests for the pure logic in fund_analyzer.core (zero network)."""

from __future__ import annotations

import pytest

from fund_analyzer import core
from fund_analyzer.core import (
    FLAG_ERROR,
    FLAG_FEW_ANALYSTS,
    FLAG_NON_EQUITY,
    FLAG_NO_PRICE,
    FLAG_NO_TARGET,
    FLAG_SUSPECT,
    FundAnalyzerError,
    Holding,
    HoldingRow,
    HoldingsUnavailableError,
    NotAFundError,
    UpsideQuote,
    analyze,
    blend_rows,
    evaluate_quote,
    normalize_ticker,
    normalize_weights,
    validate_fund_type,
)

from .conftest import FakeProvider, equity_quote


# --- input normalization ---------------------------------------------------


class TestNormalizeTicker:
    def test_strips_whitespace_dollar_and_uppercases(self):
        assert normalize_ticker("  $qqq \n") == "QQQ"

    def test_preserves_punctuation(self):
        assert normalize_ticker("$brk.b") == "BRK.B"

    def test_fund_name_rejected(self):
        with pytest.raises(FundAnalyzerError, match="Enter a ticker, not a fund name."):
            normalize_ticker("vanguard growth fund")

    @pytest.mark.parametrize("raw", ["", "   ", "$", "$$  "])
    def test_empty_rejected(self, raw):
        with pytest.raises(FundAnalyzerError, match="No ticker provided."):
            normalize_ticker(raw)


class TestNormalizeWeights:
    def test_percent_scale_divided_by_100(self):
        assert normalize_weights([8.3, 2.1]) == pytest.approx([0.083, 0.021])

    def test_fraction_scale_unchanged(self):
        assert normalize_weights([0.083, 0.021]) == pytest.approx([0.083, 0.021])

    def test_empty_ok(self):
        assert normalize_weights([]) == []

    def test_cutoff_boundary(self):
        # max <= 1.5 → treated as fractions (a 140% leveraged position is
        # conceivable); max > 1.5 → clearly percents.
        assert normalize_weights([1.4]) == pytest.approx([1.4])
        assert normalize_weights([1.6]) == pytest.approx([0.016])


# --- per-quote evaluation --------------------------------------------------


class TestEvaluateQuote:
    def test_plain_equity(self):
        q = evaluate_quote(equity_quote("AAPL", price=100.0, target=110.0))
        assert q.upside == pytest.approx(0.10)
        assert q.flags == []

    def test_non_equity_gets_no_upside(self):
        q = evaluate_quote(
            UpsideQuote(symbol="XX", price=1.0, target=1.0, quote_type="MONEYMARKET")
        )
        assert q.upside is None
        assert FLAG_NON_EQUITY in q.flags

    def test_unresolved_quote_type_counts_as_non_equity(self):
        q = evaluate_quote(UpsideQuote(symbol="CASH"))
        assert q.upside is None
        assert FLAG_NON_EQUITY in q.flags

    def test_fetch_error_flagged(self):
        q = evaluate_quote(UpsideQuote(symbol="X", error="boom"))
        assert q.upside is None
        assert FLAG_ERROR in q.flags

    @pytest.mark.parametrize("price", [None, 0.0, -5.0])
    def test_bad_price_treated_as_missing(self, price):
        q = evaluate_quote(
            UpsideQuote(symbol="X", price=price, target=50.0, quote_type="EQUITY")
        )
        assert q.upside is None
        assert q.price is None
        assert FLAG_NO_PRICE in q.flags

    @pytest.mark.parametrize("target", [None, 0.0, -1.0])
    def test_bad_target_treated_as_missing(self, target):
        q = evaluate_quote(
            UpsideQuote(symbol="X", price=50.0, target=target, quote_type="EQUITY")
        )
        assert q.upside is None
        assert q.target is None
        assert FLAG_NO_TARGET in q.flags

    def test_suspect_high_ratio(self):
        q = evaluate_quote(equity_quote("X", price=10.0, target=60.0))  # ratio 6
        assert FLAG_SUSPECT in q.flags
        assert q.upside == pytest.approx(5.0)  # still displayed
        assert not HoldingRow(Holding("X", 0.1), q).in_blend

    def test_suspect_low_ratio(self):
        q = evaluate_quote(equity_quote("X", price=100.0, target=10.0))  # ratio 0.1
        assert FLAG_SUSPECT in q.flags

    def test_sanity_bounds_inclusive(self):
        assert FLAG_SUSPECT not in evaluate_quote(
            equity_quote("X", price=10.0, target=50.0)  # ratio exactly 5.0
        ).flags
        assert FLAG_SUSPECT not in evaluate_quote(
            equity_quote("X", price=10.0, target=2.0)  # ratio exactly 0.2
        ).flags

    def test_few_analysts_flagged_but_kept(self):
        q = evaluate_quote(equity_quote("X", price=100.0, target=120.0, n_analysts=2))
        assert FLAG_FEW_ANALYSTS in q.flags
        assert q.upside == pytest.approx(0.20)
        assert HoldingRow(Holding("X", 0.1), q).in_blend

    def test_unknown_analyst_count_not_flagged(self):
        q = equity_quote("X", price=100.0, target=120.0)
        q.n_analysts = None
        assert FLAG_FEW_ANALYSTS not in evaluate_quote(q).flags


# --- blend math ------------------------------------------------------------


def _row(symbol: str, weight: float, quote: UpsideQuote) -> HoldingRow:
    return HoldingRow(Holding(symbol, weight), evaluate_quote(quote))


class TestBlend:
    def test_missing_target_rescales_not_zeroes(self):
        rows = [
            _row("A", 0.4, equity_quote("A", price=100.0, target=110.0)),  # +10%
            _row("B", 0.3, UpsideQuote(symbol="B")),  # cash-like, no upside
            _row("C", 0.3, equity_quote("C", price=100.0, target=120.0)),  # +20%
        ]
        result = blend_rows(rows)
        # Hand-computed: (0.4·0.10 + 0.3·0.20) / (0.4 + 0.3) = 0.10/0.7
        assert result.blended_upside == pytest.approx(0.10 / 0.7)
        # The wrong (missing = 0%) answer would be 0.10 over full weight.
        assert result.blended_upside != pytest.approx(0.10)
        assert result.top_n_weight == pytest.approx(1.0)
        assert result.covered_weight == pytest.approx(0.7)

    def test_suspect_row_excluded_from_blend(self):
        rows = [
            _row("A", 0.5, equity_quote("A", price=100.0, target=110.0)),
            _row("BAD", 0.5, equity_quote("BAD", price=10.0, target=90.0)),  # ratio 9
        ]
        result = blend_rows(rows)
        assert result.blended_upside == pytest.approx(0.10)
        assert result.covered_weight == pytest.approx(0.5)

    def test_no_covered_rows(self):
        rows = [_row("CASH", 0.5, UpsideQuote(symbol="CASH"))]
        result = blend_rows(rows)
        assert result.blended_upside is None
        assert result.covered_weight == 0.0

    def test_low_high_range(self):
        rows = [
            _row(
                "A",
                0.6,
                equity_quote(
                    "A", price=100.0, target=110.0, target_low=90.0, target_high=130.0
                ),
            ),
            _row(
                "B",
                0.2,
                equity_quote(
                    "B", price=50.0, target=60.0, target_low=40.0, target_high=80.0
                ),
            ),
        ]
        result = blend_rows(rows)
        # low: (0.6·(-0.10) + 0.2·(-0.20)) / 0.8 = -0.10/0.8
        assert result.blended_low == pytest.approx(-0.125)
        # high: (0.6·0.30 + 0.2·0.60) / 0.8 = 0.30/0.8
        assert result.blended_high == pytest.approx(0.375)
        assert result.range_weight == pytest.approx(0.8)

    def test_range_skips_rows_without_bounds(self):
        rows = [
            _row(
                "A",
                0.5,
                equity_quote(
                    "A", price=100.0, target=110.0, target_low=95.0, target_high=125.0
                ),
            ),
            _row("B", 0.5, equity_quote("B", price=100.0, target=105.0)),  # no bounds
        ]
        result = blend_rows(rows)
        assert result.range_weight == pytest.approx(0.5)
        assert result.blended_low == pytest.approx(-0.05)
        assert result.blended_high == pytest.approx(0.25)


# --- fund-type validation --------------------------------------------------


class TestValidateFundType:
    @pytest.mark.parametrize("quote_type", ["ETF", "MUTUALFUND"])
    def test_funds_accepted(self, quote_type):
        assert validate_fund_type("QQQ", quote_type) is None

    def test_stock_rejected(self):
        with pytest.raises(NotAFundError, match="'AAPL' is a stock, not a fund."):
            validate_fund_type("AAPL", "EQUITY")

    def test_other_types_rejected(self):
        with pytest.raises(NotAFundError, match="quote type 'INDEX'"):
            validate_fund_type("^GSPC", "INDEX")

    def test_unknown_type_warns_but_proceeds(self):
        warning = validate_fund_type("ZZZZZZ", None)
        assert warning is not None and "attempting holdings anyway" in warning


# --- analyze orchestration -------------------------------------------------


def _standard_provider() -> FakeProvider:
    return FakeProvider(
        fund_type="ETF",
        holdings=[
            Holding("AAA", 0.30, "Alpha Corp"),
            Holding("BBB", 0.20, "Beta Corp"),
            Holding("USD", 0.10, "US Dollar"),  # cash row — no quote data
        ],
        quotes={
            "AAA": equity_quote("AAA", price=100.0, target=110.0),
            "BBB": equity_quote("BBB", price=50.0, target=60.0),
        },
    )


class TestAnalyze:
    def test_end_to_end_blend_and_coverage(self):
        report = analyze("FAKE", _standard_provider(), top=10, delay=0.0)
        assert len(report.rows) == 3
        # (0.30·0.10 + 0.20·0.20) / 0.50
        assert report.blended_upside == pytest.approx((0.03 + 0.04) / 0.5)
        assert report.top_n_weight == pytest.approx(0.6)
        assert report.covered_weight == pytest.approx(0.5)
        assert report.coverage_of_top_n == pytest.approx(0.5 / 0.6)
        assert not report.low_coverage
        cash_row = report.rows[2]
        assert cash_row.quote.upside is None
        assert FLAG_NON_EQUITY in cash_row.quote.flags

    def test_fewer_than_requested_warns_with_actual_count(self):
        report = analyze("FAKE", _standard_provider(), top=10, delay=0.0)
        assert any("Only 3 holdings available" in w for w in report.warnings)

    def test_top_slices_and_does_not_warn_when_enough(self):
        report = analyze("FAKE", _standard_provider(), top=2, delay=0.0)
        assert [r.holding.symbol for r in report.rows] == ["AAA", "BBB"]
        assert not any("Only" in w for w in report.warnings)

    def test_delay_sleeps_between_fetches_only(self):
        sleeps: list[float] = []
        analyze(
            "FAKE",
            _standard_provider(),
            top=10,
            delay=0.3,
            sleep=sleeps.append,
        )
        assert sleeps == [0.3, 0.3]  # n-1 pauses for 3 holdings

    def test_one_bad_holding_never_aborts(self):
        provider = _standard_provider()
        provider.raise_for = {"BBB"}
        report = analyze("FAKE", provider, delay=0.0)
        bad = next(r for r in report.rows if r.holding.symbol == "BBB")
        assert FLAG_ERROR in bad.quote.flags
        assert bad.quote.upside is None
        # Blend continues over the remaining covered row.
        assert report.blended_upside == pytest.approx(0.10)

    def test_progress_callback_invoked_one_indexed(self):
        # The one permitted engine edit: progress(i, n, symbol) before each
        # fetch, 1-indexed, in delivered order.
        calls: list[tuple[int, int, str]] = []
        analyze("FAKE", _standard_provider(), delay=0.0, progress=lambda i, n, s: calls.append((i, n, s)))
        assert calls == [(1, 3, "AAA"), (2, 3, "BBB"), (3, 3, "USD")]

    def test_progress_callback_exception_never_aborts(self):
        def boom(i, n, symbol):
            raise RuntimeError("progress blew up")

        report = analyze("FAKE", _standard_provider(), delay=0.0, progress=boom)
        assert report.blended_upside is not None  # run completed regardless

    def test_low_coverage_warning_triggers_below_60pct(self):
        provider = FakeProvider(
            holdings=[Holding("AAA", 0.20), Holding("CASH1", 0.25), Holding("CASH2", 0.15)],
            quotes={"AAA": equity_quote("AAA", price=100.0, target=110.0)},
        )
        report = analyze("FAKE", provider, delay=0.0)
        assert report.coverage_of_top_n == pytest.approx(0.20 / 0.60)
        assert report.low_coverage
        assert any("unreliable" in w for w in report.warnings)
        # §5.3: still printed — the number itself must exist.
        assert report.blended_upside == pytest.approx(0.10)

    def test_no_low_coverage_warning_at_or_above_60pct(self):
        provider = FakeProvider(
            holdings=[Holding("AAA", 0.30), Holding("CASH", 0.20)],
            quotes={"AAA": equity_quote("AAA", price=100.0, target=110.0)},
        )
        report = analyze("FAKE", provider, delay=0.0)
        assert report.coverage_of_top_n == pytest.approx(0.6)
        assert not report.low_coverage
        assert not any("unreliable" in w for w in report.warnings)

    def test_equity_ticker_rejected(self):
        provider = FakeProvider(fund_type="EQUITY")
        with pytest.raises(NotAFundError, match="is a stock, not a fund"):
            analyze("AAPL", provider, delay=0.0)

    def test_unknown_fund_type_proceeds_with_warning(self):
        provider = _standard_provider()
        provider.fund_type = None
        report = analyze("FAKE", provider, delay=0.0)
        assert any("attempting holdings anyway" in w for w in report.warnings)
        assert report.blended_upside is not None

    def test_provider_empty_holdings_backstop(self):
        class EmptyProvider(FakeProvider):
            def get_holdings(self, ticker: str) -> list[Holding]:
                return []

        with pytest.raises(HoldingsUnavailableError, match="No holdings data"):
            analyze("FAKE", EmptyProvider(fund_type="ETF"), delay=0.0)

    def test_target_stats_recorded(self):
        provider = _standard_provider()
        provider.quotes["BBB"].target_stat = "mean"
        report = analyze("FAKE", provider, delay=0.0)
        assert report.target_stats_used == ["mean", "median"]

    def test_invalid_top_rejected(self):
        with pytest.raises(FundAnalyzerError, match="--top"):
            analyze("FAKE", _standard_provider(), top=0, delay=0.0)

    def test_duplicate_share_classes_not_deduped(self):
        provider = FakeProvider(
            holdings=[Holding("GOOGL", 0.03), Holding("GOOG", 0.028)],
            quotes={
                "GOOGL": equity_quote("GOOGL", price=200.0, target=220.0),
                "GOOG": equity_quote("GOOG", price=201.0, target=221.0),
            },
        )
        report = analyze("FAKE", provider, delay=0.0)
        assert [r.holding.symbol for r in report.rows] == ["GOOGL", "GOOG"]
        assert report.covered_weight == pytest.approx(0.058)
