"""Twelve Data provider — CROSS-VALIDATION and GAP-FILL only (never primary).

Twelve Data is a market-data API (quotes, OHLC time series, indices). In this
app it has exactly two jobs and no others:

* **gap-fill** — consulted as a *later* entry in a provider chain, only when the
  earlier providers (FMP / Yahoo) returned nothing usable;
* **cross-validation** — for a few high-impact figures (current price, benchmark
  history) it fetches a second opinion so a disagreement can be *flagged*, never
  averaged or silently substituted.

It is deliberately NOT wired for fund holdings, 13F / institutional ownership,
insider trades, news, or analyst price-target consensus — Twelve Data does not
usefully serve those, and nothing here should be extended to pretend it does.

Design mirrors :class:`~fund_analyzer.providers.fmp.FmpClient`: ONE shared
request path (:meth:`TwelveDataClient._get`) carries the per-minute throttle, the
shared cache (cache-first, always), key sanitization, and — the one difference —
a **credit** budget rather than a call budget, because Twelve Data's free tier is
metered in credits per day with a per-minute ceiling. The key never appears in a
log, error, report, or response. Absence of a key, or budget exhaustion, degrades
silently: no exception ever reaches a user's analysis because of Twelve Data.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..cache import QUOTE_TTL, CacheLike, NullCache
from ..core import FundAnalyzerError

log = logging.getLogger(__name__)

BASE_URL = "https://api.twelvedata.com"

#: Endpoint → path. Twelve Data authenticates with ``?apikey=`` (same shape as
#: FMP), so the existing ``apikey=`` redaction pattern already covers the URL.
ENDPOINTS: dict[str, str] = {
    "price": "/price",              # spot price only — the cheapest quote
    "quote": "/quote",             # price + OHLC + prev close + currency
    "time_series": "/time_series",  # daily OHLC history (split-adjusted; see NOTE)
}

#: Twelve Data charges CREDITS per request, not per call. Basic market-data
#: endpoints are 1 credit each on the free tier (verify at build time against
#: https://twelvedata.com/pricing). This is provider metadata, not a tunable
#: limit — the tunable daily/minute limits live in config.
ENDPOINT_CREDITS: dict[str, int] = {
    "price": 1,
    "quote": 1,
    "time_series": 1,
}

DEFAULT_TTLS: dict[str, float] = {
    "price": QUOTE_TTL,        # 15 min
    "quote": QUOTE_TTL,
    "time_series": 24 * 3600.0,
}

#: NOTE on adjustment semantics (§3): Twelve Data ``/time_series`` returns
#: SPLIT-adjusted OHLC, NOT dividend-adjusted, on the free tier. The app's
#: ``total_return`` series is Yahoo ``Adj Close`` (dividend + split adjusted).
#: These are DIFFERENT bases, so a Twelve Data series is used only for
#: (i) current/last-close PRICE cross-validation (like-for-like on the close) and
#: (ii) price-return gap-fill, flagged price-only — and is NEVER mixed into a
#: total-return calculation.
ADJUSTMENT_NOTE = ("Twelve Data prices are split-adjusted (not dividend-adjusted); "
                   "used for price cross-validation and price-return gap-fill only, "
                   "never mixed into total-return analytics.")


class TwelveDataError(FundAnalyzerError):
    """Base for Twelve Data failures (distinct from FMP/Yahoo errors)."""


class TwelveDataAuthError(TwelveDataError):
    """401 — Twelve Data key missing/invalid."""


AUTH_MESSAGE = ("Twelve Data key missing/invalid — set twelvedata_api_key in "
                "config.json or the TWELVEDATA_API_KEY environment variable.")


def _num(value: Any) -> float | None:
    """Finite float or None (Twelve Data returns numbers as strings)."""
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


class TwelveDataClient:
    """Throttled, cached, credit-budgeted, sanitizing Twelve Data client.

    The ONLY request path. Never raises into a caller's analysis: on any error or
    budget exhaustion it returns ``None`` and records why in its status fields.
    """

    def __init__(
        self,
        api_key: str,
        cache: CacheLike | None = None,
        rate_limit_per_min: int = 8,
        daily_credit_budget: int = 800,
        ttls: dict[str, float] | None = None,
        fetcher: Callable[[str], bytes] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._rate_per_min = max(1, int(rate_limit_per_min))
        self._daily_budget = max(0, int(daily_credit_budget))
        self._ttls = dict(DEFAULT_TTLS)
        if ttls:
            self._ttls.update(ttls)
        self._fetch = fetcher if fetcher is not None else self._download
        self._sleep = sleep
        self._clock = clock          # monotonic — per-minute window
        self._now = now              # wall clock — daily reset
        self._lock = threading.Lock()

        # -- credit accounting (independent of FMP's call budget) ------------
        self.credits_used = 0            # credits spent in the current day
        self.call_count = 0              # network calls actually made
        self._budget_exhausted = False   # daily budget hit → disabled for the day
        self._day_key = self._today()

        # -- per-minute ceiling (token window) -------------------------------
        self._minute_start = self._clock()
        self._minute_credits = 0

    # -- period bookkeeping --------------------------------------------------

    def _today(self) -> int:
        """Integer day index from the wall clock (UTC), for the daily reset."""
        try:
            return int(self._now() // 86400)
        except Exception:  # noqa: BLE001 — clock must never break the client
            return 0

    def _roll_day_if_needed(self) -> None:
        today = self._today()
        if today != self._day_key:
            self._day_key = today
            self.credits_used = 0
            self._budget_exhausted = False
            self._minute_credits = 0

    # -- availability + status ----------------------------------------------

    def available(self) -> bool:
        """True when a key is configured AND the daily budget is not exhausted."""
        self._roll_day_if_needed()
        return bool(self._api_key) and not self._budget_exhausted

    @property
    def budget_exhausted(self) -> bool:
        self._roll_day_if_needed()
        return self._budget_exhausted

    def status(self) -> dict[str, Any]:
        """Operator-metrics snapshot (surfaced alongside FMP's counters)."""
        self._roll_day_if_needed()
        return {
            "configured": bool(self._api_key),
            "credits_used": self.credits_used,
            "daily_credit_budget": self._daily_budget,
            "credits_remaining": max(0, self._daily_budget - self.credits_used),
            "calls": self.call_count,
            "rate_limit_per_min": self._rate_per_min,
            "budget_exhausted": self._budget_exhausted,
        }

    # -- key sanitization (identical guarantee to FMP) ----------------------

    def _sanitize(self, text: str) -> str:
        from ..security import redact_secrets

        out = redact_secrets(text, extra=self._api_key or None)
        if self._api_key:
            out = out.replace(urllib.parse.quote(self._api_key, safe=""), "***")
        return out

    # -- the shared request path --------------------------------------------

    def _reserve_minute_credits(self, cost: int) -> None:
        """Enforce the per-minute credit ceiling: back off until the window has
        room, then account the spend. Called under ``self._lock``."""
        now = self._clock()
        if now - self._minute_start >= 60.0:
            self._minute_start = now
            self._minute_credits = 0
        if self._minute_credits + cost > self._rate_per_min:
            wait = 60.0 - (now - self._minute_start)
            if wait > 0:
                self._sleep(wait)
            self._minute_start = self._clock()
            self._minute_credits = 0
        self._minute_credits += cost

    def _get(self, endpoint: str, cache_suffix: str, **params: Any) -> Any | None:
        """Fetch one endpoint through cache → daily-budget → per-minute throttle.

        Returns parsed JSON, or ``None`` for any unavailable/failed/over-budget
        condition. NEVER raises into the caller (degrade, never fail — §2.3).
        """
        if not self._api_key:
            return None
        self._roll_day_if_needed()
        if self._budget_exhausted:
            return None

        cache_key = f"twelvedata:{endpoint}:{cache_suffix}"
        ttl = self._ttls.get(endpoint, QUOTE_TTL)
        cached = self._cache.get(cache_key, ttl)
        if cached is not None:
            return cached.get("data")          # cache-first: no credit spent

        cost = ENDPOINT_CREDITS.get(endpoint, 1)

        with self._lock:
            # Daily budget: refuse BEFORE any network call, and disable for the
            # day so later requests short-circuit with zero upstream calls.
            if self.credits_used + cost > self._daily_budget:
                if not self._budget_exhausted:
                    log.info("Twelve Data daily credit budget (%d) reached — disabled "
                             "for the day; cross-validation and gap-fill unavailable.",
                             self._daily_budget)
                self._budget_exhausted = True
                return None
            self._reserve_minute_credits(cost)
            self.credits_used += cost
            self.call_count += 1

        query = dict(params)
        query["apikey"] = self._api_key
        url = f"{BASE_URL}{ENDPOINTS[endpoint]}?{urllib.parse.urlencode(query)}"
        try:
            raw = self._fetch(url)
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code == 429:
                # Per-minute or daily rate: one bounded back-off + retry.
                log.debug("Twelve Data 429 on %s — backing off once", endpoint)
                self._sleep(1.0)
                try:
                    raw = self._fetch(url)
                except Exception as exc2:  # noqa: BLE001
                    log.debug("Twelve Data %s still failing after back-off: %s",
                              endpoint, self._sanitize(str(exc2)))
                    return None
            elif code == 401:
                log.debug("Twelve Data auth rejected (401)")
                return None
            else:
                log.debug("Twelve Data %s failed: %s", endpoint,
                          self._sanitize(f"{code}"))
                return None
        except Exception as exc:  # noqa: BLE001 — network trouble → None
            log.debug("Twelve Data %s unreachable: %s", endpoint, self._sanitize(str(exc)))
            return None

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.debug("Twelve Data %s returned non-JSON", endpoint)
            return None
        # Twelve Data signals problems in-body: {"status":"error","code":..,"message":..}
        if isinstance(data, dict) and data.get("status") == "error":
            code = data.get("code")
            message = self._sanitize(str(data.get("message", "")))
            if code == 401:
                log.debug("Twelve Data invalid key")
                return None
            if code == 429:
                # Credit/rate limit reported in-body → stop spending for the day.
                self._budget_exhausted = True
                log.info("Twelve Data reported a rate/credit limit — disabled for the day.")
                return None
            log.debug("Twelve Data %s error body: %s", endpoint, message)
            return None
        self._cache.set(cache_key, {"data": data})
        return data

    def _download(self, url: str) -> bytes:  # pragma: no cover - network
        request = urllib.request.Request(url, headers={"User-Agent": "FundAnalyzer/3.0"})
        with urllib.request.urlopen(request, timeout=30, context=_ssl_context()) as resp:
            return resp.read()

    # -- capability methods (§3) --------------------------------------------

    def get_price(self, symbol: str) -> float | None:
        """Current spot price for ``symbol`` (1 credit), or None."""
        data = self._get("price", symbol, symbol=symbol)
        if isinstance(data, dict):
            return _num(data.get("price"))
        return None

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        """Price + previous close + currency + as-of date (1 credit), or None."""
        data = self._get("quote", symbol, symbol=symbol)
        if not isinstance(data, dict) or not data:
            return None
        close = _num(data.get("close"))
        if close is None and data.get("price") is not None:
            close = _num(data.get("price"))
        as_of = data.get("datetime") or (data.get("timestamp") and None)
        return {
            "symbol": symbol,
            "price": close,
            "previous_close": _num(data.get("previous_close")),
            "currency": data.get("currency"),
            "as_of": str(as_of)[:10] if as_of else None,
            "exchange": data.get("exchange"),
        }

    def last_close(self, symbol: str) -> tuple[float, str | None] | None:
        """``(close, as_of_date)`` for like-for-like price cross-validation (§5.5).

        Prefers the quote's dated close so the comparison is same-day where the
        provider discloses the date; falls back to the spot price (undated)."""
        q = self.get_quote(symbol)
        if q and q.get("price") is not None:
            return float(q["price"]), q.get("as_of")
        price = self.get_price(symbol)
        return (price, None) if price is not None else None

    def get_time_series(self, symbol: str, *, outputsize: int = 30,
                        interval: str = "1day") -> list[dict[str, Any]] | None:
        """Daily OHLC history as ``[{date, close}]`` — SPLIT-adjusted, price-only.

        See :data:`ADJUSTMENT_NOTE`: this is NOT dividend-adjusted and must never
        be mixed into a total-return calculation. Used for price-return gap-fill
        of thin symbols and benchmark-close cross-validation only.
        """
        data = self._get("time_series", f"{symbol}:{interval}:{outputsize}",
                          symbol=symbol, interval=interval, outputsize=outputsize)
        if not isinstance(data, dict):
            return None
        values = data.get("values")
        if not isinstance(values, list) or not values:
            return None
        out = []
        for row in values:
            if not isinstance(row, dict):
                continue
            close = _num(row.get("close"))
            if close is not None:
                out.append({"date": str(row.get("datetime"))[:10], "close": close})
        return out or None


_SSL_CONTEXT: ssl.SSLContext | None = None


def _ssl_context() -> ssl.SSLContext:  # pragma: no cover - network setup
    """A verifying TLS context, using certifi's CA bundle when available.

    On stock macOS Python the system trust store is often not wired up, so
    ``create_default_context()`` fails every HTTPS handshake with
    CERTIFICATE_VERIFY_FAILED. certifi (already a transitive dependency via
    yfinance) provides a portable bundle — we still VERIFY, just against a
    known-good CA set rather than a possibly-empty system store.
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        try:
            import certifi

            _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
        except Exception:  # noqa: BLE001 — fall back to the system default
            _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT
