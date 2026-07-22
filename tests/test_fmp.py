"""Offline FMP provider tests (§2): fake fetcher, no network, no real key."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest

from fund_analyzer.cache import Cache, NullCache
from fund_analyzer.config import Config
from fund_analyzer.core import FLAG_TARGETS_DISAGREE, UpsideQuote
from fund_analyzer.engine import build_quote_provider, resolve_fmp_key
from fund_analyzer.providers.fmp import (
    AUTH_MESSAGE,
    QUOTA_MESSAGE,
    FmpAuthError,
    FmpClient,
    FmpQuoteProvider,
    FmpQuotaError,
)

KEY = "SECRET-TEST-KEY-123"


def _http_error(code: int, body: bytes = b"{}", url: str = "u") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "err", None, io.BytesIO(body))


class FakeFetcher:
    """Serves canned JSON per endpoint path; records every URL fetched."""

    def __init__(self, responses: dict[str, object]):
        self.responses = responses  # path-fragment → payload | Exception
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        for fragment, payload in self.responses.items():
            if fragment in url:
                if isinstance(payload, Exception):
                    raise payload
                return json.dumps(payload).encode()
        return b"[]"


def _client(responses, cache=None, rate=6000, **kw) -> tuple[FmpClient, FakeFetcher]:
    fetcher = FakeFetcher(responses)
    client = FmpClient(
        KEY,
        cache=cache if cache is not None else NullCache(),
        rate_limit_per_min=rate,
        fetcher=fetcher,
        sleep=lambda s: None,
        **kw,
    )
    return client, fetcher


class TestClientCore:
    def test_no_key_unavailable_and_raises(self):
        client = FmpClient("", fetcher=lambda url: b"[]")
        assert client.available() is False
        with pytest.raises(FmpAuthError, match="key missing/invalid"):
            client._get("quote", "AAPL", symbol="AAPL")

    def test_throttle_spacing(self):
        sleeps: list[float] = []
        ticks = iter([0.0, 0.0, 0.0, 1.0, 1.0, 2.0])  # monotonic clock stub
        client = FmpClient(
            KEY,
            rate_limit_per_min=60,  # → min interval 1.0 s
            fetcher=lambda url: b"[]",
            sleep=sleeps.append,
            clock=lambda: next(ticks),
        )
        client._get("quote", "A", symbol="A")
        client._get("quote", "B", symbol="B")
        assert sleeps and sleeps[0] == pytest.approx(1.0)  # second call waited

    def test_cache_hits_skip_network(self, tmp_path):
        client, fetcher = _client(
            {"stable/quote": [{"price": 10.0}]}, cache=Cache(tmp_path)
        )
        client.get_quote("AAPL")
        first = client.call_count
        client.get_quote("AAPL")
        assert client.call_count == first  # served from cache
        assert len(fetcher.urls) == first

    def test_error_taxonomy_auth(self):
        client, _ = _client({"stable/quote": _http_error(401)})
        with pytest.raises(FmpAuthError, match="key missing/invalid"):
            client._get("quote", "AAPL", symbol="AAPL")

    def test_error_taxonomy_quota(self):
        client, _ = _client({"stable/quote": _http_error(429)})
        with pytest.raises(FmpQuotaError, match="rate/credit limit"):
            client._get("quote", "AAPL", symbol="AAPL")

    def test_in_body_invalid_key_maps_to_auth(self):
        client, _ = _client({"stable/quote": {"Error Message": "Invalid API KEY."}})
        with pytest.raises(FmpAuthError):
            client._get("quote", "AAPL", symbol="AAPL")

    def test_plan_gated_403_disables_endpoint_once(self, caplog):
        client, fetcher = _client({"stable/grades-consensus": _http_error(403)})
        with caplog.at_level("WARNING"):
            assert client._get("grades", "AAPL", symbol="AAPL") is None
        assert client.is_plan_gated("grades")
        calls = client.call_count
        assert client._get("grades", "MSFT", symbol="MSFT") is None  # no fetch
        assert client.call_count == calls
        assert sum("gated by your plan" in r.message for r in caplog.records) == 1

    def test_api_key_never_in_errors_or_logs(self, caplog):
        # HTTPError body echoes the full URL (key included) — must be scrubbed.
        error = _http_error(403, body=f"denied url apikey={KEY}".encode())
        client, _ = _client({"stable/quote": error})
        with caplog.at_level("DEBUG"):
            client._get("quote", "AAPL", symbol="AAPL")
        for record in caplog.records:
            assert KEY not in record.getMessage()

    def test_failures_never_cached(self, tmp_path):
        cache = Cache(tmp_path)
        client, _ = _client({"stable/quote": _http_error(500)}, cache=cache)
        assert client._get("quote", "AAPL", symbol="AAPL") is None
        good, _ = _client({"stable/quote": [{"price": 5.0}]}, cache=cache)
        assert good.get_quote("AAPL")["price"] == pytest.approx(5.0)


class TestCapabilities:
    def test_quote_merges_price_and_targets(self):
        client, _ = _client(
            {
                "stable/quote": [{"price": 100.0, "priceAvg200": 90.0, "marketCap": 5e9}],
                "stable/price-target-consensus": [
                    {"targetMedian": 120.0, "targetConsensus": 118.0,
                     "targetHigh": 150.0, "targetLow": 95.0}
                ],
            }
        )
        quote = client.get_quote("AAPL")
        assert quote["price"] == pytest.approx(100.0)
        assert quote["target_median"] == pytest.approx(120.0)
        assert quote["price_avg_200"] == pytest.approx(90.0)

    def test_grades_with_tipranks_passthrough(self):
        client, _ = _client(
            {
                "stable/grades-consensus": [
                    {"strongBuy": 10, "buy": 20, "hold": 5, "sell": 2,
                     "strongSell": 1, "consensus": "Buy",
                     "tipranksSuccessRate": 0.62}
                ]
            }
        )
        grades = client.get_analyst_grades("AAPL")
        assert grades["strong_buy"] == 10 and grades["consensus"] == "Buy"
        assert grades["tipranks_tipranksSuccessRate"] == 0.62  # labeled source

    def test_insider_stats_aggregates_quarters(self):
        client, _ = _client(
            {
                "stable/insider-trading/statistics": [
                    {"year": 2026, "quarter": 2, "acquiredTransactions": 3,
                     "disposedTransactions": 5, "totalAcquired": 1000,
                     "totalDisposed": 4000},
                    {"year": 2026, "quarter": 1, "acquiredTransactions": 2,
                     "disposedTransactions": 1, "totalAcquired": 500,
                     "totalDisposed": 200},
                ]
            }
        )
        stats = client.get_insider_stats("AAPL", months=6)
        assert stats["buy_count"] == 5 and stats["sell_count"] == 6
        assert stats["buy_volume"] == pytest.approx(1500)
        assert stats["as_of"] == "2026Q2"
        assert stats["window_months"] == 6

    def test_insider_fallback_when_stats_gated(self):
        import datetime as dt

        recent = (dt.date.today() - dt.timedelta(days=30)).isoformat()
        client, _ = _client(
            {
                "stable/insider-trading/statistics": _http_error(403),
                "stable/insider-trading/search": [
                    {"transactionDate": recent, "securitiesTransacted": 100,
                     "price": 50.0, "acquisitionOrDisposition": "A"},
                    {"transactionDate": recent, "securitiesTransacted": 40,
                     "price": 50.0, "acquisitionOrDisposition": "D"},
                ],
            }
        )
        stats = client.get_insider_stats("AAPL", months=6)
        assert stats["source"] == "fmp:insider_search"
        assert stats["buy_count"] == 1 and stats["sell_count"] == 1
        assert stats["buy_volume"] == pytest.approx(5000.0)
        assert stats["sell_volume"] == pytest.approx(2000.0)

    def test_institutional_prev_from_change(self):
        client, _ = _client(
            {
                "stable/institutional-ownership": [
                    {"investorsHolding": 2200, "investorsHoldingChange": 200,
                     "ownershipPercent": 71.5, "date": "2026-03-31"}
                ]
            }
        )
        inst = client.get_institutional("AAPL")
        assert inst["investors"] == 2200 and inst["investors_prev"] == 2000
        assert inst["as_of"] == "2026-03-31"

    def test_fundamentals_merge(self):
        client, _ = _client(
            {
                "stable/ratios": [{"priceToEarningsRatio": 25.0,
                                   "priceToEarningsGrowthRatio": 1.8,
                                   "grossProfitMargin": 0.45,
                                   "netProfitMargin": 0.25,
                                   "debtToEquityRatio": 1.2, "date": "2025-12-31"}],
                "stable/key-metrics": [{"returnOnEquity": 0.30, "revenueGrowth": 0.08}],
                "stable/profile": [{"sector": "Technology"}],
            }
        )
        fundamentals = client.get_fundamentals("AAPL")
        assert fundamentals["peg"] == pytest.approx(1.8)
        assert fundamentals["roe"] == pytest.approx(0.30)
        assert fundamentals["sector"] == "Technology"

    def test_missing_coverage_is_none_not_zero(self):
        client, _ = _client({})  # every endpoint returns []
        assert client.get_analyst_grades("OBSCURE") is None
        assert client.get_insider_stats("OBSCURE") is None
        assert client.get_institutional("OBSCURE") is None


class _FakeYahoo:
    def __init__(self, quote: UpsideQuote):
        self._quote = quote

    def get_quote(self, symbol):
        return self._quote

    def get_fund_type(self, ticker):
        return "ETF"

    def get_holdings(self, ticker):
        return []

    def get_holdings_as_of(self, ticker):
        return None

    def get_expected_move(self, symbol):
        return None

    def get_multiples(self, symbol):
        return None


def _yahoo_quote(price=100.0, target=100.0) -> UpsideQuote:
    return UpsideQuote(
        symbol="AAPL", price=price, target=target, target_stat="median",
        quote_type="EQUITY", n_analysts=30, resolved_symbol="AAPL",
    )


class TestFmpQuoteProvider:
    def test_fmp_target_overrides_yahoo(self):
        client, _ = _client(
            {"stable/price-target-consensus": [{"targetMedian": 130.0}],
             "stable/quote": [{"price": 101.0}]}
        )
        provider = FmpQuoteProvider(client, _FakeYahoo(_yahoo_quote(target=100.0)))
        quote = provider.get_quote("AAPL")
        assert quote.target == pytest.approx(130.0)
        assert quote.target_stat == "median"
        assert quote.price == pytest.approx(100.0)  # yahoo price kept

    def test_cross_validation_flags_divergence(self):
        client, _ = _client(
            {"stable/price-target-consensus": [{"targetMedian": 130.0}]}
        )
        provider = FmpQuoteProvider(
            client, _FakeYahoo(_yahoo_quote(price=100.0, target=100.0)),
            cross_validate=True,
        )
        quote = provider.get_quote("AAPL")  # |130-100|/100 = 0.30 > 0.10
        assert FLAG_TARGETS_DISAGREE in quote.flags

    def test_agreement_not_flagged(self):
        client, _ = _client(
            {"stable/price-target-consensus": [{"targetMedian": 105.0}]}
        )
        provider = FmpQuoteProvider(
            client, _FakeYahoo(_yahoo_quote(price=100.0, target=100.0)),
            cross_validate=True,
        )
        assert FLAG_TARGETS_DISAGREE not in provider.get_quote("AAPL").flags

    def test_fmp_failure_passes_yahoo_through(self):
        client, _ = _client({"stable/quote": _http_error(429),
                             "stable/price-target-consensus": _http_error(429)})
        provider = FmpQuoteProvider(client, _FakeYahoo(_yahoo_quote(target=111.0)))
        quote = provider.get_quote("AAPL")
        assert quote.target == pytest.approx(111.0)  # untouched fallback


class TestEngineWiring:
    def test_default_config_uses_plain_yahoo(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        from fund_analyzer.providers.yahoo import YahooProvider

        provider = build_quote_provider(Config(), Cache(tmp_path))
        assert isinstance(provider, YahooProvider)

    def test_fmp_listed_without_key_falls_back(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        from fund_analyzer.providers.yahoo import YahooProvider

        config = Config(targets_providers=["fmp", "yahoo"])
        provider = build_quote_provider(config, Cache(tmp_path))
        assert isinstance(provider, YahooProvider)  # graceful §9.7

    def test_fmp_selected_with_key(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        config = Config(targets_providers=["fmp", "yahoo"], fmp_api_key=KEY)
        provider = build_quote_provider(config, Cache(tmp_path))
        assert isinstance(provider, FmpQuoteProvider)
        assert provider._cross_validate is True

    def test_env_key_resolution(self, monkeypatch):
        monkeypatch.setenv("FMP_API_KEY", "ENVKEY")
        assert resolve_fmp_key(Config()) == "ENVKEY"
        assert resolve_fmp_key(Config(fmp_api_key="CFG")) == "CFG"


class TestStockReportEndpoints:
    """Phase 1: profile / peers / earnings fetch for the per-stock report (§1,§5,§6)."""

    def test_get_profile_parses_identity(self):
        client, _ = _client({"profile": [{
            "symbol": "AAPL", "companyName": "Apple Inc.", "description": "Makes phones.",
            "image": "https://img.example.com/AAPL.png", "exchangeShortName": "NASDAQ",
            "sector": "Technology", "industry": "Consumer Electronics", "mktCap": 3.0e12,
            "price": 200.0, "beta": 1.2, "range": "150-260", "currency": "USD",
            "country": "US", "website": "https://apple.com", "isEtf": False, "isFund": False,
        }]})
        prof = client.get_profile("AAPL")
        assert prof["name"] == "Apple Inc." and prof["logo_url"].endswith("AAPL.png")
        assert prof["exchange"] == "NASDAQ" and prof["sector"] == "Technology"
        assert prof["market_cap"] == 3.0e12 and prof["beta"] == 1.2
        assert prof["currency"] == "USD" and prof["is_etf"] is False

    def test_get_profile_none_when_empty(self):
        client, _ = _client({})  # unmatched → "[]" → no rows
        assert client.get_profile("ZZZZ") is None

    def test_get_peers(self):
        client, _ = _client({"stock-peers": [{"symbol": "AAPL", "peersList": ["MSFT", "goog", "DELL"]}]})
        assert client.get_peers("AAPL") == ["MSFT", "GOOG", "DELL"]

    def test_get_peers_none_when_empty(self):
        client, _ = _client({"stock-peers": [{"symbol": "AAPL", "peersList": []}]})
        assert client.get_peers("AAPL") is None

    def test_get_earnings_history_surprises_and_next_date(self):
        client, _ = _client({
            "income-statement": [
                {"date": "2023-09-30", "revenue": 383000.0, "epsdiluted": 6.13},
                {"date": "2022-09-30", "revenue": 394000.0, "epsdiluted": 6.11},
            ],
            "earnings": [
                {"date": "2024-11-01", "epsActual": None, "epsEstimated": 1.6},   # future
                {"date": "2024-08-01", "epsActual": 1.40, "epsEstimated": 1.35},  # past
                {"date": "2024-05-01", "epsActual": 1.53, "epsEstimated": 1.50},
            ],
        })
        earn = client.get_earnings("AAPL")
        # history reversed to chronological
        assert [h["date"] for h in earn["history"]] == ["2022-09-30", "2023-09-30"]
        assert earn["history"][-1]["eps"] == 6.13
        # only reported quarters become surprises; the null-actual row is the next date
        assert earn["next_date"] == "2024-11-01"
        assert [s["date"] for s in earn["surprises"]] == ["2024-08-01", "2024-05-01"]
        assert earn["surprises"][0]["actual"] == 1.40

    def test_get_earnings_none_when_all_empty(self):
        client, _ = _client({})
        assert client.get_earnings("ZZZZ") is None

    def test_get_key_metrics_merges_and_maps(self):
        client, _ = _client({
            "key-metrics": [{"enterpriseValue": 3.3e12, "evToEBITDA": 40.0,
                             "freeCashFlowYield": 0.02, "currentRatio": 3.5, "date": "2024-06-30"}],
            "ratios": [{"priceToEarningsRatio": 55.0, "priceToBookRatio": 45.0,
                        "priceToSalesRatio": 30.0, "netProfitMargin": 0.45,
                        "returnOnEquity": 0.90, "returnOnAssets": 0.40,
                        "debtToEquityRatio": 0.20, "dividendYield": 0.0004}],
        })
        km = client.get_key_metrics("NVDA")
        assert km["enterprise_value"] == 3.3e12 and km["ev_ebitda"] == 40.0
        assert km["pe"] == 55.0 and km["pb"] == 45.0 and km["ps"] == 30.0
        assert km["net_margin"] == 0.45 and km["roe"] == 0.90 and km["roa"] == 0.40
        assert km["as_of"] == "2024-06-30"

    def test_get_key_metrics_none_when_empty(self):
        client, _ = _client({})
        assert client.get_key_metrics("ZZZZ") is None

    def test_get_dividends_recent_and_history(self):
        client, _ = _client({"dividends": [
            {"date": "2024-05-10", "dividend": 0.10, "frequency": "Quarterly"},
            {"date": "2024-02-10", "dividend": 0.10},
        ]})
        div = client.get_dividends("AAPL")
        assert div["ex_date"] == "2024-05-10" and div["last_dividend"] == 0.10
        assert len(div["history"]) == 2

    def test_get_dividends_none_for_non_payer(self):
        client, _ = _client({})
        assert client.get_dividends("BRK-B") is None
