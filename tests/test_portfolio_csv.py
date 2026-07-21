"""Phase 4 tests (§12.5) — broker-proof CSV ingestion.

Fixtures for formats A/B/C and one deliberately awful "broker chaos" file, all
parsing to the same clean model: weight normalization disclosed; lots aggregated
with weighted-average cost; cash → cash weight excluded from the risky book;
unresolved ticker listed + dropped; negative shares flagged and excluded when
shorts are off; P&L arithmetic including simple annualized-since-purchase.
"""

from __future__ import annotations

import pytest

from fund_analyzer import portfolio_csv as pc

# --- fixtures ---------------------------------------------------------------

FORMAT_A = """ticker,shares
AAPL,10
MSFT,5
CASH,1000
"""

FORMAT_B = """symbol,weight
VTI,60
BND,30
VXUS,10
"""

FORMAT_C = """Symbol,Quantity,Cost Basis,Purchase Date
AAPL,10,150.00,2023-01-03
AAPL,5,170.00,2023-06-01
MSFT,8,300.00,2022-12-15
"""

# preamble, footer, $, thousands commas, (parens) negative, %, BOM, semicolons
BROKER_CHAOS = (
    "﻿Account Statement — Acme Brokerage\n"
    "Generated 2024-01-15;;;\n"
    "\n"
    "Symbol;Quantity;Price;Weight\n"
    "AAPL;10;\"$1,234.56\";45%\n"
    "MSFT;5;$987.00;30%\n"
    "SHORTCO;(20);$50.00;-5%\n"
    "CASH;2,500;$1.00;25%\n"
    "\n"
    "Disclaimer: past performance is not indicative of future results.\n"
    "This statement is for informational purposes only.\n"
)


class TestNumberCleaner:
    @pytest.mark.parametrize("raw,expected", [
        ("$1,234.56", 1234.56), ("(123)", -123.0), ("12.5%", 12.5),
        ("  $2,500 ", 2500.0), ("-45", -45.0), ("", None), ("n/a", None),
        ('"1,000.00"', 1000.0), ("3.14", 3.14),
    ])
    def test_clean_number(self, raw, expected):
        assert pc._clean_number(raw) == expected


class TestFormatDetection:
    def test_detects_a_b_c(self):
        assert pc.parse_portfolio_csv(FORMAT_A).format == "A"
        assert pc.parse_portfolio_csv(FORMAT_B).format == "B"
        assert pc.parse_portfolio_csv(FORMAT_C).format == "C"


class TestFormatA:
    def test_shares_and_cash(self):
        p = pc.parse_portfolio_csv(FORMAT_A)
        by = {pos.ticker: pos for pos in p.positions}
        assert by["AAPL"].shares == 10 and by["MSFT"].shares == 5
        assert by["CASH"].is_cash and "cash" in by["CASH"].flags

    def test_weights_from_prices_and_cash_excluded(self):
        p = pc.parse_portfolio_csv(FORMAT_A)
        p = pc.resolve_weights(p, {"AAPL": 200.0, "MSFT": 400.0})
        by = {pos.ticker: pos for pos in p.positions}
        # value: AAPL 2000, MSFT 2000, cash 1000 → total 5000
        assert by["AAPL"].weight == pytest.approx(2000 / 5000)
        assert by["MSFT"].weight == pytest.approx(2000 / 5000)
        assert p.cash_weight == pytest.approx(1000 / 5000)
        # cash is NOT in the risky set
        risky = {pos.ticker for pos in p.risky_positions()}
        assert "CASH" not in risky and risky == {"AAPL", "MSFT"}

    def test_unresolved_ticker_dropped_and_disclosed(self):
        p = pc.parse_portfolio_csv(FORMAT_A)
        p = pc.resolve_weights(p, {"AAPL": 200.0})   # MSFT price missing
        assert "MSFT" in p.dropped
        assert any("MSFT" in d for d in p.disclosures)
        by = {pos.ticker: pos for pos in p.positions}
        assert "unresolved" in by["MSFT"].flags


class TestFormatB:
    def test_normalized_to_one(self):
        p = pc.resolve_weights(pc.parse_portfolio_csv(FORMAT_B))
        by = {pos.ticker: pos.weight for pos in p.positions}
        assert sum(by.values()) == pytest.approx(1.0)
        assert by["VTI"] == pytest.approx(0.6)

    def test_normalization_disclosed_when_not_100(self):
        csv_text = "ticker,weight\nAAA,50\nBBB,46.4\n"   # sums to 96.4%
        p = pc.resolve_weights(pc.parse_portfolio_csv(csv_text))
        assert any("96.4" in d for d in p.disclosures)
        assert sum(pos.weight for pos in p.positions) == pytest.approx(1.0)

    def test_accepts_fractions(self):
        p = pc.resolve_weights(pc.parse_portfolio_csv("ticker,weight\nAAA,0.7\nBBB,0.3\n"))
        by = {pos.ticker: pos.weight for pos in p.positions}
        assert by["AAA"] == pytest.approx(0.7)


class TestFormatC:
    def test_lot_aggregation_weighted_average_cost(self):
        p = pc.parse_portfolio_csv(FORMAT_C)
        by = {pos.ticker: pos for pos in p.positions}
        # AAPL: 10@150 + 5@170 → 15 shares, weighted-avg cost (10*150+5*170)/15
        assert by["AAPL"].shares == 15
        assert by["AAPL"].cost_basis == pytest.approx((10 * 150 + 5 * 170) / 15)
        assert len(by["AAPL"].lots) == 2

    def test_pnl_and_annualized_since_purchase(self):
        p = pc.parse_portfolio_csv(FORMAT_C)
        p = pc.resolve_weights(p, {"AAPL": 200.0, "MSFT": 330.0}, as_of="2024-01-03")
        by = {pos.ticker: pos for pos in p.positions}
        aapl = by["AAPL"]
        # cost_value = 15 * 156.667 = 2350; market = 15*200 = 3000; pnl = 650
        assert aapl.cost_value == pytest.approx(15 * (10 * 150 + 5 * 170) / 15)
        assert aapl.pnl_abs == pytest.approx(3000 - 2350)
        assert aapl.pnl_pct == pytest.approx(650 / 2350)
        # earliest lot 2023-01-03 → exactly 365 days to 2024-01-03
        total_ret = 200.0 / aapl.cost_basis - 1.0
        assert aapl.annualized_since_purchase == pytest.approx(total_ret * 365.25 / 365, rel=1e-6)
        # portfolio totals present
        assert p.total_pnl_abs is not None and p.total_pnl_pct is not None


class TestBrokerChaos:
    def test_parses_through_preamble_footer_and_dirt(self):
        p = pc.parse_portfolio_csv(BROKER_CHAOS)
        by = {pos.ticker: pos for pos in p.positions}
        # header found despite 3 preamble lines; footer disclaimer ignored
        assert set(by) >= {"AAPL", "MSFT", "SHORTCO", "CASH"}
        assert by["AAPL"].shares == 10
        assert by["SHORTCO"].shares == -20 and by["SHORTCO"].is_short
        assert by["CASH"].is_cash
        # disclaimer text did not become a position
        assert "DISCLAIMER" not in by and "THIS" not in by

    def test_semicolon_delimiter_and_dollar_thousands(self):
        p = pc.parse_portfolio_csv(BROKER_CHAOS)
        # "Price" is a cost synonym per §2.1 ⇒ shares + cost ⇒ format C
        assert p.format == "C"
        by = {pos.ticker: pos for pos in p.positions}
        # "$1,234.56" survived the cleaner as AAPL's cost basis
        assert by["AAPL"].cost_basis == pytest.approx(1234.56)
        assert by["MSFT"].cost_basis == pytest.approx(987.0)

    def test_short_excluded_when_shorts_off(self):
        p = pc.parse_portfolio_csv(BROKER_CHAOS)
        p = pc.resolve_weights(p, {"AAPL": 100.0, "MSFT": 100.0, "SHORTCO": 50.0},
                               allow_shorts=False)
        risky = {pos.ticker for pos in p.risky_positions(allow_shorts=False)}
        assert "SHORTCO" not in risky
        assert any("short" in d.lower() for d in p.disclosures)

    def test_short_included_when_shorts_on(self):
        p = pc.parse_portfolio_csv(BROKER_CHAOS)
        risky = {pos.ticker for pos in p.risky_positions(allow_shorts=True)}
        assert "SHORTCO" in risky


class TestRobustness:
    def test_empty_and_headerless(self):
        assert pc.parse_portfolio_csv("").positions == []
        p = pc.parse_portfolio_csv("just,some,random\n1,2,3\n")
        assert p.positions == [] and p.warnings

    def test_never_crashes_on_weird_rows(self):
        weird = "ticker,shares\nAAPL,abc\n,,\nMSFT,\n\"\",5\n"
        p = pc.parse_portfolio_csv(weird)   # must not raise
        by = {pos.ticker: pos for pos in p.positions}
        assert "AAPL" in by                 # AAPL parsed (shares None from 'abc')
