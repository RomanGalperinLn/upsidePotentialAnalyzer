"""Twelve Data provider — Phase 1: key handling, credit budget, throttle, cache.

Fully offline: a fake fetcher (records every URL), a fake clock, and a fake
wall-clock drive the per-minute ceiling and the daily-budget reset with zero
network. The invariants under test are the ones that keep a small free tier from
becoming a liability: cache-first, an independent credit counter, silent
degradation on budget exhaustion, and a key that never surfaces.
"""

from __future__ import annotations

import json

import pytest

from fund_analyzer.providers import twelvedata as td

KEY = "td_secret_key_abcdef0123456789"


class FakeCache:
    def __init__(self):
        self.store: dict[str, dict] = {}

    def get(self, key, ttl):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value


class Fetcher:
    """Records URLs; returns a canned JSON body per endpoint."""

    def __init__(self, body=None, error=None):
        self.urls: list[str] = []
        self._body = body if body is not None else {"price": "214.29"}
        self._error = error

    def __call__(self, url):
        self.urls.append(url)
        if self._error is not None:
            raise self._error
        return json.dumps(self._body).encode("utf-8")

    @property
    def calls(self):
        return len(self.urls)


class Clock:
    """Injectable monotonic + wall clock."""

    def __init__(self, t=1000.0, wall=1_000_000.0):
        self.t = t
        self.wall = wall

    def mono(self):
        return self.t

    def now(self):
        return self.wall

    def advance(self, dt):
        self.t += dt
        self.wall += dt


def _client(fetcher=None, cache=None, clock=None, rate=8, budget=800, sleeps=None):
    clock = clock or Clock()
    fetcher = fetcher or Fetcher()

    def sleep(s):
        if sleeps is not None:
            sleeps.append(s)
        clock.advance(s)                      # sleeping advances the fake clock

    return td.TwelveDataClient(
        KEY, cache=cache or FakeCache(), rate_limit_per_min=rate,
        daily_credit_budget=budget, fetcher=fetcher, sleep=sleep,
        clock=clock.mono, now=clock.now), fetcher, clock


# --- §7.1 key handling -------------------------------------------------------


class TestKeyHandling:
    def test_no_key_is_unavailable_and_never_calls(self):
        f = Fetcher()
        c = td.TwelveDataClient("", fetcher=f)
        assert not c.available()
        assert c.get_price("AAPL") is None
        assert c.get_quote("AAPL") is None
        assert f.calls == 0

    def test_key_sanitized_from_urls_and_errors(self):
        c, _, _ = _client()
        enc = __import__("urllib.parse", fromlist=["quote"]).quote(KEY, safe="")
        text = f"boom apikey={enc} raw={KEY}"
        out = c._sanitize(text)
        assert KEY not in out and enc not in out

    def test_key_registered_with_global_redaction(self):
        from fund_analyzer import security
        from fund_analyzer.config import Config
        from fund_analyzer.engine import build_twelvedata_client
        cfg = Config(twelvedata_api_key=KEY)
        build_twelvedata_client(cfg)                 # registers the key
        assert KEY not in security.redact_secrets(f"leak {KEY} here")

    def test_key_absent_degrades_everything_else_unchanged(self):
        # A missing key must not raise anywhere — analysis proceeds without TD.
        c = td.TwelveDataClient("", fetcher=Fetcher())
        assert c.status()["configured"] is False
        assert c.get_time_series("AAPL") is None

    def test_key_not_exposed_to_frontend(self):
        # api.get_config surfaces a boolean, never the key (§7.1).
        import os
        from fund_analyzer.api import Api
        os.environ["TWELVEDATA_API_KEY"] = KEY
        try:
            r = Api().get_config()
        finally:
            del os.environ["TWELVEDATA_API_KEY"]
        flat = str(r)
        assert "twelvedata_configured" in flat and r["data"]["twelvedata_configured"] is True
        assert KEY not in flat and "twelvedata_api_key" not in flat

    def test_key_never_in_a_rendered_report(self):
        # A stock report built with a TD key never contains the key anywhere.
        import sys
        sys.path.insert(0, "tests")
        from test_stock_engine import FakeMarket, FakeFMP, FakeQP, NOW
        from fund_analyzer import stock_engine as se
        from fund_analyzer.report import stock_builder as sb

        class LiveTD:
            _api_key = KEY
            def available(self):
                return True
            def get_price(self, s):
                return None
            def last_close(self, s):
                return (200.4, "2026-07-31")

        rep = se.build_stock_report("NVDA", config=__import__(
            "fund_analyzer.config", fromlist=["Config"]).Config(twelvedata_api_key=KEY),
            market=FakeMarket(), quote_provider=FakeQP(), fmp_client=FakeFMP(),
            td_client=LiveTD(), now=NOW, save_snapshot=False)
        html = sb.render_stock_html(rep)
        assert KEY not in html and KEY not in str(rep)

    def test_forced_error_never_leaks_key(self):
        # Even a raised HTTPError whose body echoes the key is scrubbed in logs.
        import urllib.error
        err = urllib.error.HTTPError("https://x?apikey=" + KEY, 500, "err", {}, None)
        c, _, _ = _client(fetcher=Fetcher(error=err))
        # returns None (degrade) and the sanitizer scrubs the key from any text
        assert c.get_price("AAPL") is None
        assert KEY not in c._sanitize(f"500 error at https://x?apikey={KEY}")


# --- §7.2 budget / rate / cache ---------------------------------------------


class TestBudgetAndRate:
    def test_cache_first_one_upstream_call_for_n_requests(self):
        cache = FakeCache()
        f = Fetcher({"price": "100"})
        c, _, _ = _client(fetcher=f, cache=cache)
        for _ in range(5):
            assert c.get_price("AAPL") == 100.0
        assert f.calls == 1                          # cache-first (§2.2)
        assert c.credits_used == 1

    def test_daily_budget_exhaustion_disables_with_zero_further_calls(self):
        f = Fetcher({"price": "100"})
        c, _, _ = _client(fetcher=f, budget=3)
        for i in range(3):
            assert c.get_price(f"SYM{i}") == 100.0   # 3 distinct symbols → 3 credits
        assert f.calls == 3 and c.credits_used == 3
        # 4th distinct request would exceed the budget → refused, no upstream call
        before = f.calls
        assert c.get_price("SYM_OVER") is None
        assert f.calls == before                     # ZERO further upstream calls
        assert c.budget_exhausted and not c.available()
        # and it STAYS disabled
        assert c.get_quote("ANOTHER") is None and f.calls == before

    def test_per_minute_ceiling_backs_off_then_proceeds(self):
        sleeps: list[float] = []
        clock = Clock()
        f = Fetcher({"price": "100"})
        c, _, _ = _client(fetcher=f, clock=clock, rate=2, budget=800, sleeps=sleeps)
        c.get_price("A"); c.get_price("B")           # fills the 2-credit minute window
        c.get_price("C")                             # must back off ~60s, then proceed
        assert any(s > 0 for s in sleeps)            # a back-off happened
        assert f.calls == 3                          # but the call still went through

    def test_counter_independent_of_fmp(self):
        # TD credits are its own; nothing here touches an FMP counter.
        c, _, _ = _client(fetcher=Fetcher({"price": "1"}))
        c.get_price("AAPL")
        assert c.credits_used == 1 and c.call_count == 1
        assert "credits_used" in c.status()

    def test_daily_reset_on_new_day(self):
        f = Fetcher({"price": "100"})
        clock = Clock()
        c, _, _ = _client(fetcher=f, clock=clock, budget=2)
        c.get_price("A"); c.get_price("B")
        assert c.get_price("C") is None and c.budget_exhausted
        clock.advance(86_400 + 10)                   # next calendar day
        assert c.available() and c.credits_used == 0
        assert c.get_price("D") == 100.0

    def test_in_body_rate_limit_disables_for_the_day(self):
        f = Fetcher({"status": "error", "code": 429, "message": "API credits limit"})
        c, _, _ = _client(fetcher=f, budget=800)
        assert c.get_price("AAPL") is None
        assert c.budget_exhausted                     # in-body 429 → disabled (§2.3)


# --- capability parsing ------------------------------------------------------


class TestCapabilities:
    def test_get_quote_parses_close_and_currency(self):
        f = Fetcher({"symbol": "AAPL", "close": "214.29", "previous_close": "212.0",
                     "currency": "USD", "datetime": "2026-07-31"})
        c, _, _ = _client(fetcher=f)
        q = c.get_quote("AAPL")
        assert q["price"] == 214.29 and q["currency"] == "USD" and q["as_of"] == "2026-07-31"

    def test_last_close_returns_dated_close(self):
        f = Fetcher({"close": "500.5", "datetime": "2026-07-30", "currency": "USD"})
        c, _, _ = _client(fetcher=f)
        assert c.last_close("SPY") == (500.5, "2026-07-30")

    def test_time_series_parses_and_flags_price_only(self):
        f = Fetcher({"values": [{"datetime": "2026-07-31", "close": "10"},
                                {"datetime": "2026-07-30", "close": "9"}]})
        c, _, _ = _client(fetcher=f)
        series = c.get_time_series("AAPL", outputsize=2)
        assert series == [{"date": "2026-07-31", "close": 10.0},
                          {"date": "2026-07-30", "close": 9.0}]
        assert "split-adjusted" in td.ADJUSTMENT_NOTE
