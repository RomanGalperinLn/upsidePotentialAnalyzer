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
