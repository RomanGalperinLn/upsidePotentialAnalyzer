"""§8: provider behavior against recorded fixture shapes, chain fallback incl. a
raising provider, key-gated adapters over httpx.MockTransport, holdings parsing.
Zero network access."""
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pandas as pd
import pytest

from spyglass.fetch.holdings import NotAFundError, fetch_holdings
from spyglass.fetch.quotes import fetch_quote
from spyglass.fetch.targets.base import get_target
from spyglass.fetch.targets.finnhub import FinnhubTargets
from spyglass.fetch.targets.fmp import FmpTargets
from spyglass.fetch.targets.yfin import YFinanceTargets
from spyglass.models import PriceTarget

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text())


class FakeTicker:
    """Duck-typed yfinance.Ticker built from a recorded fixture."""

    def __init__(self, fund_fixture=None, target_fixture=None):
        self._fund = fund_fixture
        self._tgt = target_fixture

    @property
    def info(self):
        if self._tgt:
            return self._tgt["info_subset"]
        return self._fund["info_subset"]

    @property
    def fast_info(self):
        return self._tgt["fast_info"]

    @property
    def analyst_price_targets(self):
        return self._tgt["analyst_price_targets"]

    @property
    def funds_data(self):
        outer = self

        class FD:
            @property
            def top_holdings(self):
                rows = outer._fund["top_holdings"]["rows"]
                df = pd.DataFrame(rows).set_index("Symbol")
                df.index.name = outer._fund["top_holdings"]["index_name"]
                return df

            @property
            def asset_classes(self):
                return outer._fund.get("asset_classes", {})
        return FD()


# ---------------- yfinance provider from fixtures ----------------

def test_yfin_target_from_fixture():
    fx = load("target_aapl.json")
    p = YFinanceTargets(ticker_factory=lambda s: FakeTicker(target_fixture=fx))
    t = p.get_target("AAPL")
    assert t.mean == pytest.approx(fx["analyst_price_targets"]["mean"])
    assert t.n_analysts == fx["info_subset"]["numberOfAnalystOpinions"]
    assert t.provider == "yfinance" and t.currency is None


def test_yfin_falls_back_to_info_keys():
    fx = load("target_brk_b.json")

    class NoApt(FakeTicker):
        @property
        def analyst_price_targets(self):
            raise RuntimeError("endpoint down")
    p = YFinanceTargets(ticker_factory=lambda s: NoApt(target_fixture=fx))
    t = p.get_target("BRK-B")
    assert t is not None
    assert t.mean == pytest.approx(fx["info_subset"]["targetMeanPrice"])


def test_yfin_no_mean_means_no_target():
    fx = {"analyst_price_targets": {}, "info_subset": {"numberOfAnalystOpinions": 5},
          "fast_info": {}}
    p = YFinanceTargets(ticker_factory=lambda s: FakeTicker(target_fixture=fx))
    assert p.get_target("XYZ") is None


def test_quote_from_fixture_and_fallback():
    fx = load("target_2330_tw.json")
    q = fetch_quote("2330.TW", ticker_factory=lambda s: FakeTicker(target_fixture=fx))
    assert q.price == pytest.approx(fx["fast_info"]["lastPrice"])
    assert q.currency == "TWD"

    class NoFast(FakeTicker):
        @property
        def fast_info(self):
            raise KeyError("lastPrice")
    q2 = fetch_quote("2330.TW", ticker_factory=lambda s: NoFast(target_fixture=fx))
    assert q2.price == pytest.approx(fx["info_subset"]["currentPrice"])


# ---------------- chain runner ----------------

class Boom:
    name = "boom"

    def get_target(self, symbol):
        raise RuntimeError("provider exploded")


class Fixed:
    name = "fixed"

    def __init__(self, mean=100.0):
        self._mean = mean

    def get_target(self, symbol):
        return PriceTarget(symbol=symbol, mean=self._mean, median=None, high=None,
                           low=None, n_analysts=5, currency=None, provider=self.name,
                           as_of=datetime.now(timezone.utc))


class Empty:
    name = "empty"

    def get_target(self, symbol):
        return None


def test_chain_falls_through_raising_and_empty_providers():
    t = get_target("AAPL", [Boom(), Empty(), Fixed(123.0)])
    assert t is not None and t.provider == "fixed" and t.mean == 123.0


def test_chain_all_fail_is_none():
    assert get_target("AAPL", [Boom(), Empty()]) is None


# ---------------- optional adapters over MockTransport ----------------

def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=10.0)


def test_fmp_parses_consensus():
    def handler(request):
        assert "price-target-consensus" in str(request.url)
        return httpx.Response(200, json=[{"symbol": "AAPL", "targetHigh": 400.0,
                                          "targetLow": 215.0, "targetConsensus": 315.7,
                                          "targetMedian": 315.0}])
    p = FmpTargets("k", client=_client(handler))
    t = p.get_target("AAPL")
    assert t.mean == 315.7 and t.provider == "fmp" and t.n_analysts is None


def test_fmp_auth_failure_disables_provider_not_run():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(403, json={"Error": "upgrade required"})
    p = FmpTargets("k", client=_client(handler))
    assert p.get_target("AAPL") is None
    assert p.get_target("MSFT") is None                 # no second HTTP call
    assert calls["n"] == 1 and p._auth_failed


def test_finnhub_parses_target_with_analyst_count():
    def handler(request):
        return httpx.Response(200, json={"symbol": "AAPL", "targetMean": 316.0,
                                         "targetMedian": 315.0, "targetHigh": 400.0,
                                         "targetLow": 215.0, "numberOfAnalysts": 41,
                                         "lastUpdated": "2026-07-01 09:00:00"})
    p = FinnhubTargets("k", client=_client(handler))
    t = p.get_target("AAPL")
    assert t.mean == 316.0 and t.n_analysts == 41 and t.provider == "finnhub"
    assert t.as_of.year == 2026 and t.as_of.month == 7


def test_finnhub_zeros_mean_no_target():
    def handler(request):
        return httpx.Response(200, json={"targetMean": 0, "numberOfAnalysts": 0})
    p = FinnhubTargets("k", client=_client(handler))
    assert p.get_target("XX") is None


def test_backoff_retries_5xx_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=[{"targetConsensus": 100.0}])
    import spyglass.backoff as bk
    orig = bk.time.sleep
    bk.time.sleep = lambda s: None
    try:
        p = FmpTargets("k", client=_client(handler))
        t = p.get_target("AAPL")
    finally:
        bk.time.sleep = orig
    assert t is not None and calls["n"] == 3


# ---------------- holdings parsing from fixtures ----------------

def test_holdings_from_fixture_spy():
    fx = load("holdings_spy.json")
    hr = fetch_holdings("SPY", top_n=10, ticker_factory=lambda s: FakeTicker(fund_fixture=fx))
    assert hr.fund_type == "ETF" and len(hr.holdings) == 10
    assert all(h.asset_class == "equity" for h in hr.holdings)
    assert 0 < sum(h.weight for h in hr.holdings) < 1.0        # fractions, not percents


def test_holdings_foreign_symbols_pass_through():
    fx = load("holdings_vxus.json")
    hr = fetch_holdings("VXUS", top_n=10, ticker_factory=lambda s: FakeTicker(fund_fixture=fx))
    syms = [h.symbol for h in hr.holdings]
    assert "2330.TW" in syms and "005930.KS" in syms


def test_equity_rejected_as_not_a_fund():
    fx = {"info_subset": {"quoteType": "EQUITY", "longName": "Apple Inc"}}
    with pytest.raises(NotAFundError):
        fetch_holdings("AAPL", ticker_factory=lambda s: FakeTicker(fund_fixture=fx))
