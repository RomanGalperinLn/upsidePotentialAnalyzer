"""Audit F-2 regression — the fund-meta category fallback must actually fire.

The original code used ``data.setdefault("category", ...)`` after having
already set ``category`` (possibly to None) from ``.info`` — and setdefault
never replaces an existing None, so the ``funds_data.fund_overview``
categoryName silently never landed. Result at runtime: category=None for
virtually every mutual fund → the benchmark resolver's whole category layer
(Layer 1: size/style/sector/region) was dead, styles defaulted to blend, and
funds landed on SPY-family benchmarks. Verified live in the 2026-07 audit
(every battery fund printed ``raw category: (none)``).
"""

from __future__ import annotations

from fund_analyzer.providers.marketdata import MarketDataProvider


class _FundsData:
    def __init__(self, category_name):
        self.fund_overview = {"categoryName": category_name, "legalType": "MF"}
        self.sector_weightings = {}
        self.asset_classes = {}


class _FakeTicker:
    """yfinance .info WITHOUT a category (the common mutual-fund case) but
    funds_data carrying the Morningstar categoryName."""

    def __init__(self, symbol):
        self.info = {"longName": "Artisan Small Cap Investor", "quoteType": "MUTUALFUND"}
        self.funds_data = _FundsData("Small Growth")


class _FakeTickerWithInfoCategory:
    def __init__(self, symbol):
        self.info = {"longName": "Some Fund", "category": "Large Value"}
        self.funds_data = _FundsData("SHOULD NOT WIN")


def test_category_fallback_fires_when_info_lacks_category():
    provider = MarketDataProvider(ticker_factory=_FakeTicker)
    meta = provider.get_fund_meta("ARTSX")
    assert meta["category"] == "Small Growth"      # was None before the fix


def test_info_category_still_wins_when_present():
    provider = MarketDataProvider(ticker_factory=_FakeTickerWithInfoCategory)
    meta = provider.get_fund_meta("XXXX")
    assert meta["category"] == "Large Value"


class _StockTicker:
    """An equity's .info, carrying the company-identity fields the stock report
    needs when no FMP profile is configured."""

    def __init__(self, symbol):
        self.info = {"longName": "Apple Inc.", "quoteType": "EQUITY",
                     "sector": "Technology", "industry": "Consumer Electronics",
                     "fullExchangeName": "NasdaqGS", "country": "United States",
                     "website": "https://www.apple.com",
                     "longBusinessSummary": "Apple Inc. designs consumer electronics.",
                     "marketCap": 3.28e12, "currency": "USD", "beta": 1.1,
                     "averageVolume": 5.4e7, "sharesOutstanding": 1.5e10}
        self.funds_data = None


def test_stock_identity_fields_surfaced_from_info():
    """The report was empty because these fields were fetched but never
    extracted — get_fund_meta now surfaces them (no extra network call)."""
    meta = MarketDataProvider(ticker_factory=_StockTicker).get_fund_meta("AAPL")
    assert meta["name"] == "Apple Inc."
    assert meta["sector"] == "Technology"
    assert meta["industry"] == "Consumer Electronics"
    assert meta["exchange"] == "NasdaqGS"
    assert meta["description"].startswith("Apple Inc. designs")
    assert meta["market_cap"] == 3.28e12
    assert meta["shares_outstanding"] == 1.5e10


class _FundsDataOps:
    """funds_data with a fund_operations frame carrying turnover + expense rows."""
    def __init__(self, turnover=0.27, expense=0.0075):
        import pandas as pd
        self.fund_overview = {"categoryName": "Large Blend"}
        self.fund_operations = pd.DataFrame(
            {"fund": {"Annual Report Expense Ratio (net)": expense,
                      "Annual Holdings Turnover": turnover}})
        self.sector_weightings = {}
        self.asset_classes = {}


class _TickerWithTurnover:
    def __init__(self, symbol):
        self.info = {"longName": "Some Fund", "annualHoldingsTurnover": 0.99}
        self.funds_data = _FundsDataOps()


class _TickerTurnoverInfoOnly:
    def __init__(self, symbol):
        self.info = {"longName": "Info Fund", "annualHoldingsTurnover": 0.42}
        class _Empty:
            fund_overview = {}
            fund_operations = None
            sector_weightings = {}
            asset_classes = {}
        self.funds_data = _Empty()


def test_turnover_ratio_from_fund_operations():
    from fund_analyzer.providers.marketdata import MarketDataProvider
    meta = MarketDataProvider(ticker_factory=_TickerWithTurnover).get_fund_meta("QQQ")
    assert meta["turnover_ratio"] == 0.27          # operations row wins over .info


def test_turnover_ratio_from_info_fallback():
    from fund_analyzer.providers.marketdata import MarketDataProvider
    meta = MarketDataProvider(ticker_factory=_TickerTurnoverInfoOnly).get_fund_meta("XXXX")
    assert meta["turnover_ratio"] == 0.42


def test_turnover_ratio_none_when_absent():
    from fund_analyzer.providers.marketdata import MarketDataProvider
    meta = MarketDataProvider(ticker_factory=_FakeTicker).get_fund_meta("ARTSX")
    assert meta.get("turnover_ratio") is None      # not fabricated to 0
