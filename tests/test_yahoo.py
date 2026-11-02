"""Offline tests for the Yahoo provider: parsing, retries, backoff.

Network calls are impossible here — yf.Ticker is monkeypatched with fakes.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from yfinance.exceptions import YFRateLimitError

from fund_analyzer.cache import Cache, NullCache
from fund_analyzer.core import HoldingsUnavailableError
from fund_analyzer.providers import yahoo
from fund_analyzer.providers.yahoo import (
    HoldingsSchemaError,
    YahooBlockedError,
    YahooProvider,
    dash_variant,
    is_blocked_error,
    parse_top_holdings,
    resolve_weight_column,
    with_backoff,
)


def _df(columns: dict[str, list[Any]], index: list[Any]) -> pd.DataFrame:
    return pd.DataFrame(columns, index=pd.Index(index, name="Symbol"))


# --- weight-column resolution (§ schema drift) ------------------------------


class TestResolveWeightColumn:
    @pytest.mark.parametrize(
        "alias", ["Holding Percent", "holdingPercent", "Weight", "% Assets"]
    )
    def test_known_aliases(self, alias):
        df = _df({"Name": ["A"], alias: [0.08]}, ["AAA"])
        assert resolve_weight_column(df) == alias

    def test_numeric_fallback_percent_scale(self):
        df = _df({"Name": ["A", "B"], "Mystery": [8.3, 2.0]}, ["AAA", "BBB"])
        assert resolve_weight_column(df) == "Mystery"

    def test_numeric_fallback_fraction_scale(self):
        df = _df({"Name": ["A"], "Mystery": [0.083]}, ["AAA"])
        assert resolve_weight_column(df) == "Mystery"

    def test_numeric_fallback_skips_out_of_range_columns(self):
        df = _df(
            {"MarketValue": [2.5e9, 1.1e9], "Pct": [7.7, 3.2]}, ["AAA", "BBB"]
        )
        assert resolve_weight_column(df) == "Pct"

    def test_unresolvable_reports_actual_columns(self):
        df = _df({"Name": ["A"], "MarketValue": [2.5e9]}, ["AAA"])
        with pytest.raises(HoldingsSchemaError, match=r"\['Name', 'MarketValue'\]"):
            resolve_weight_column(df)

    def test_alias_beats_earlier_numeric_decoy_column(self):
        # A numeric in-range column ordered BEFORE the alias must not win:
        # aliases have priority over the numeric fallback.
        df = _df({"Shares": [50.0], "Holding Percent": [0.08]}, ["AAA"])
        assert resolve_weight_column(df) == "Holding Percent"


class TestParseTopHoldings:
    def test_percent_weights_normalized_to_fractions(self):
        df = _df({"Name": ["A", "B"], "Holding Percent": [8.3, 2.1]}, ["AAA", "BBB"])
        holdings = parse_top_holdings(df, "FAKE", min_rows=1)   # mechanic test, floor N/A
        assert [h.weight for h in holdings] == pytest.approx([0.083, 0.021])

    def test_fraction_weights_kept(self):
        df = _df({"Holding Percent": [0.083, 0.021]}, ["AAA", "BBB"])
        holdings = parse_top_holdings(df, "FAKE", min_rows=1)
        assert [h.weight for h in holdings] == pytest.approx([0.083, 0.021])

    def test_symbols_coerced_to_str(self):
        df = _df({"Holding Percent": [0.05, 0.04]}, [1306, "AAPL"])
        holdings = parse_top_holdings(df, "FAKE", min_rows=1)
        assert [h.symbol for h in holdings] == ["1306", "AAPL"]

    def test_names_captured_when_present(self):
        df = _df({"Name": ["Alpha"], "Holding Percent": [0.05]}, ["AAA"])
        assert parse_top_holdings(df, "FAKE", min_rows=1)[0].name == "Alpha"

    def test_nan_weight_becomes_zero(self):
        df = _df({"Holding Percent": [0.05, float("nan")]}, ["AAA", "BBB"])
        holdings = parse_top_holdings(df, "FAKE", min_rows=1)
        assert holdings[1].weight == 0.0

    @pytest.mark.parametrize("df", [None, pd.DataFrame()])
    def test_none_or_empty_raises_clear_error(self, df):
        with pytest.raises(HoldingsUnavailableError, match="unsupported|may not"):
            parse_top_holdings(df, "SOMEFUND")

    def test_five_to_nine_rows_ok_but_below_floor_rejected(self):
        # New policy (§A1): a degenerately-small frame (<5) is transient/partial
        # data and rejected; 5-9 rows is a normal partial top-holdings list.
        ok = _df({"Holding Percent": [0.2] * 6}, [f"S{i}" for i in range(6)])
        assert len(parse_top_holdings(ok, "FAKE")) == 6
        few = _df({"Holding Percent": [0.5, 0.3]}, ["AAA", "BBB"])
        with pytest.raises(HoldingsUnavailableError, match="too few"):
            parse_top_holdings(few, "FAKE")


# --- dot→dash fallback (§ punctuation mismatch) -----------------------------


class TestDashVariant:
    def test_dot_becomes_dash(self):
        assert dash_variant("BRK.B") == "BRK-B"

    def test_no_dot_no_variant(self):
        assert dash_variant("AAPL") is None


class _FakeFastInfo:
    def __init__(self, last_price: float | None):
        self._last_price = last_price

    @property
    def last_price(self) -> float:
        if self._last_price is None:
            raise KeyError("currentTradingPeriod")  # matches live BRK.B behavior
        return self._last_price


class _FakeTicker:
    """Stands in for yf.Ticker; behavior driven by a per-symbol registry."""

    def __init__(self, symbol: str, registry: dict[str, dict], calls: list[str]):
        calls.append(symbol)
        self._entry = registry.get(symbol, {})

    @property
    def info(self) -> dict:
        value = self._entry.get("info", {})
        if isinstance(value, Exception):
            raise value
        return value

    @property
    def fast_info(self) -> _FakeFastInfo:
        return _FakeFastInfo(self._entry.get("fast_price"))

    @property
    def analyst_price_targets(self) -> dict:
        value = self._entry.get("targets")
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise ValueError("no targets")
        return value

    @property
    def funds_data(self):
        value = self._entry.get("funds_data")
        if isinstance(value, Exception):
            raise value
        return value


class _FakeFundsData:
    def __init__(self, top_holdings):
        self._top_holdings = top_holdings

    @property
    def top_holdings(self):
        if isinstance(self._top_holdings, Exception):
            raise self._top_holdings
        return self._top_holdings


@pytest.fixture
def fake_yahoo(monkeypatch):
    """Patch yf.Ticker inside the provider module; returns (registry, calls)."""
    registry: dict[str, dict] = {}
    calls: list[str] = []
    monkeypatch.setattr(
        yahoo.yf, "Ticker", lambda symbol: _FakeTicker(symbol, registry, calls)
    )
    return registry, calls


def _provider() -> YahooProvider:
    return YahooProvider(cache=NullCache(), sleep=lambda s: None)


class TestGetQuoteRetry:
    def test_dot_symbol_falls_back_to_dash(self, fake_yahoo):
        registry, calls = fake_yahoo
        registry["BRK.B"] = {"info": {}}  # hollow, like live BRK.B
        registry["BRK-B"] = {
            "info": {
                "quoteType": "EQUITY",
                "currentPrice": 490.0,
                "targetMedianPrice": 550.0,
                "numberOfAnalystOpinions": 12,
                "currency": "USD",
            }
        }
        quote = _provider().get_quote("BRK.B")
        assert calls == ["BRK.B", "BRK-B"]
        assert quote.symbol == "BRK.B"  # display symbol stays as reported
        assert quote.resolved_symbol == "BRK-B"
        assert quote.price == pytest.approx(490.0)
        assert quote.target == pytest.approx(550.0)
        assert quote.target_stat == "median"

    def test_international_suffix_not_blindly_replaced(self, fake_yahoo):
        registry, calls = fake_yahoo
        registry["RIO.L"] = {
            "info": {
                "quoteType": "EQUITY",
                "currentPrice": 5000.0,
                "targetMedianPrice": 5500.0,
                "currency": "GBp",
            }
        }
        quote = _provider().get_quote("RIO.L")
        assert calls == ["RIO.L"]  # succeeded as-is → no dash attempt
        assert quote.resolved_symbol == "RIO.L"

    def test_both_variants_dead_returns_empty_quote(self, fake_yahoo):
        registry, calls = fake_yahoo
        registry["XX.Y"] = {"info": {}}
        registry["XX-Y"] = {"info": {}}
        quote = _provider().get_quote("XX.Y")
        assert calls == ["XX.Y", "XX-Y"]
        assert quote.price is None and quote.target is None

    def test_empty_quote_never_cached(self, fake_yahoo, tmp_path):
        # An all-None quote may just be a swallowed transient network error —
        # caching it would poison re-runs for QUOTE_TTL.
        registry, calls = fake_yahoo
        registry["DEAD"] = {"info": {}}
        store = Cache(tmp_path)
        provider = YahooProvider(cache=store, sleep=lambda s: None)
        provider.get_quote("DEAD")
        first = len(calls)
        provider.get_quote("DEAD")
        assert len(calls) == 2 * first  # re-fetched, not served from cache

    def test_resolved_quote_is_cached(self, fake_yahoo, tmp_path):
        registry, calls = fake_yahoo
        registry["AAA"] = {"info": {"quoteType": "EQUITY", "currentPrice": 10.0}}
        store = Cache(tmp_path)
        provider = YahooProvider(cache=store, sleep=lambda s: None)
        provider.get_quote("AAA")
        fetches = len(calls)
        assert YahooProvider(cache=store, sleep=lambda s: None).get_quote(
            "AAA"
        ).price == pytest.approx(10.0)
        assert len(calls) == fetches  # served from cache


class TestFetchQuoteFields:
    def test_price_resolution_order(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["A"] = {
            "info": {"quoteType": "EQUITY", "currentPrice": 10.0, "regularMarketPrice": 11.0}
        }
        registry["B"] = {"info": {"quoteType": "EQUITY", "regularMarketPrice": 11.0}}
        registry["C"] = {"info": {"quoteType": "EQUITY"}, "fast_price": 12.0}
        provider = _provider()
        assert provider.get_quote("A").price == pytest.approx(10.0)
        assert provider.get_quote("B").price == pytest.approx(11.0)
        assert provider.get_quote("C").price == pytest.approx(12.0)

    def test_median_preferred_over_mean(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["A"] = {
            "info": {"quoteType": "EQUITY", "currentPrice": 10.0},
            "targets": {"median": 12.0, "mean": 13.0, "low": 9.0, "high": 15.0},
        }
        quote = _provider().get_quote("A")
        assert quote.target == pytest.approx(12.0)
        assert quote.target_stat == "median"
        assert quote.target_low == pytest.approx(9.0)
        assert quote.target_high == pytest.approx(15.0)

    def test_mean_fallback_recorded(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["A"] = {
            "info": {
                "quoteType": "EQUITY",
                "currentPrice": 10.0,
                "targetMeanPrice": 13.0,
            }
        }
        quote = _provider().get_quote("A")
        assert quote.target == pytest.approx(13.0)
        assert quote.target_stat == "mean"

    def test_info_raising_is_survivable(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["A"] = {"info": ValueError("HTTP Error 404: not found"), "fast_price": 5.0}
        quote = _provider().get_quote("A")
        assert quote.price == pytest.approx(5.0)  # fast_info still consulted
        assert quote.quote_type is None


# --- holdings via provider -------------------------------------------------


class TestGetHoldings:
    def test_parses_dataframe(self, fake_yahoo):
        registry, _ = fake_yahoo
        df = _df({"Name": ["Alpha", "B", "C", "D", "E"],
                  "Holding Percent": [0.08, 0.06, 0.05, 0.04, 0.03]},
                 ["AAA", "BBB", "CCC", "DDD", "EEE"])   # ≥5 rows clears the floor
        registry["FUND"] = {"funds_data": _FakeFundsData(df)}
        holdings = _provider().get_holdings("FUND")
        assert holdings[0].symbol == "AAA"
        assert holdings[0].weight == pytest.approx(0.08)

    def test_fetch_error_becomes_unavailable(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["BAD"] = {"funds_data": ValueError("HTTP Error 404: Not Found")}
        with pytest.raises(HoldingsUnavailableError, match="may not exist"):
            _provider().get_holdings("BAD")

    def test_none_holdings_becomes_unavailable(self, fake_yahoo):
        registry, _ = fake_yahoo
        registry["EMPTY"] = {"funds_data": _FakeFundsData(None)}
        with pytest.raises(HoldingsUnavailableError):
            _provider().get_holdings("EMPTY")

    def test_holdings_cached(self, fake_yahoo, tmp_path):
        registry, calls = fake_yahoo
        df = _df({"Holding Percent": [0.08, 0.06, 0.05, 0.04, 0.03]},
                 ["AAA", "BBB", "CCC", "DDD", "EEE"])   # ≥5 rows clears the floor
        registry["FUND"] = {"funds_data": _FakeFundsData(df)}
        store = Cache(tmp_path)
        provider = YahooProvider(cache=store, sleep=lambda s: None)
        provider.get_holdings("FUND")
        fetches = len(calls)
        provider2 = YahooProvider(cache=store, sleep=lambda s: None)
        again = provider2.get_holdings("FUND")
        assert len(calls) == fetches  # served from cache, no new Ticker call
        assert again[0].symbol == "AAA"


# --- backoff (§ rate limiting) ---------------------------------------------


class TestBackoff:
    def test_retries_rate_limit_then_succeeds(self):
        sleeps: list[float] = []
        attempts = {"n": 0}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise YFRateLimitError()
            return 42

        assert with_backoff(flaky, what="test", sleep=sleeps.append) == 42
        assert sleeps == [1.0, 2.0]

    def test_gives_up_with_actionable_message(self):
        sleeps: list[float] = []

        def always_blocked():
            raise YFRateLimitError()

        with pytest.raises(YahooBlockedError, match="Yahoo blocked the request"):
            with_backoff(always_blocked, what="test", sleep=sleeps.append)
        assert sleeps == [1.0, 2.0, 4.0]

    def test_non_block_errors_propagate_immediately(self):
        sleeps: list[float] = []

        def broken():
            raise ValueError("HTTP Error 404: Not Found")

        with pytest.raises(ValueError):
            with_backoff(broken, what="test", sleep=sleeps.append)
        assert sleeps == []

    @pytest.mark.parametrize(
        "message,expected",
        [
            ("HTTP Error 429: Too Many Requests", True),
            ("HTTP Error 401: Unauthorized", True),
            ("HTTP Error 403: Forbidden", True),
            ("HTTP Error 404: Not Found", False),
            ("connection reset by peer", False),
            # Status codes must match as whole numbers, not substrings —
            # these are 404s for Tokyo-listed symbols whose digits embed
            # 401/403/429.
            ("404 Client Error for url: .../quoteSummary/4013.T", False),
            ("404 Client Error for url: .../quoteSummary/4034.T", False),
            ("404 Client Error for url: .../quoteSummary/4295.T", False),
        ],
    )
    def test_block_detection_by_message(self, message, expected):
        assert is_blocked_error(RuntimeError(message)) is expected

    def test_yf_rate_limit_error_detected_by_type(self):
        assert is_blocked_error(YFRateLimitError())
