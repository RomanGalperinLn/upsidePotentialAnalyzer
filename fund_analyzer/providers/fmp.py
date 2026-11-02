"""Financial Modeling Prep (FMP) provider — signals data + optional targets.

Design constraints (v3 spec §2, enforced here):

* ONE shared request path (`FmpClient._get`) carries throttling (configurable
  calls/minute), caching (per-capability TTLs), error classification, and
  API-key sanitization. No method talks to the network any other way.
* Endpoint paths and parameter names live in the single :data:`ENDPOINTS`
  table below. VERIFICATION NOTE (2026-07-20): FMP rejects unauthenticated
  requests before routing (a deliberately fake path returns the same 401 as
  real ones), so paths could not be individually confirmed without a key;
  they follow FMP's published /stable docs and are centrally editable here
  if any has drifted.
* Error taxonomy is distinct from Yahoo's: :class:`FmpAuthError` ("key
  missing/invalid"), :class:`FmpQuotaError` ("rate/credit limit"), and
  plan-gated 403s which DISABLE that endpoint for the session with a
  one-time notice instead of failing the run.
* The API key is never logged and never appears in exception text — every
  outbound URL and caught error is scrubbed via :meth:`FmpClient._sanitize`.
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
from ..core import (
    FLAG_TARGETS_DISAGREE,
    FundAnalyzerError,
    Holding,
    UpsideQuote,
)

log = logging.getLogger(__name__)

BASE_URL = "https://financialmodelingprep.com"

#: Every endpoint in one place (§2): capability → (path, default params).
ENDPOINTS: dict[str, str] = {
    "quote": "/stable/quote",
    "price_target": "/stable/price-target-consensus",
    "grades": "/stable/grades-consensus",
    "grades_detail": "/stable/grades",
    "insider_stats": "/stable/insider-trading/statistics",
    "insider_search": "/stable/insider-trading/search",
    "institutional": "/stable/institutional-ownership/symbol-positions-summary",
    "key_metrics": "/stable/key-metrics",
    "ratios": "/stable/ratios",
    "profile": "/stable/profile",
    "screener": "/stable/company-screener",
    "stock_peers": "/stable/stock-peers",
    "income_statement": "/stable/income-statement",
    "earnings": "/stable/earnings",
    "dividends": "/stable/dividends",
    "stock_news": "/stable/news/stock",
}

#: Default TTLs (seconds) per capability; overridable via config.
DEFAULT_TTLS: dict[str, float] = {
    "quote": QUOTE_TTL,  # 15 min
    "price_target": QUOTE_TTL,
    "grades": 6 * 3600.0,
    "grades_detail": 6 * 3600.0,
    "insider_stats": 12 * 3600.0,
    "insider_search": 12 * 3600.0,
    "institutional": 24 * 3600.0,
    "key_metrics": 24 * 3600.0,
    "ratios": 24 * 3600.0,
    "profile": 24 * 3600.0,
    "screener": 3600.0,
    "stock_peers": 24 * 3600.0,
    "income_statement": 24 * 3600.0,
    "earnings": 12 * 3600.0,
    "dividends": 24 * 3600.0,
    # Headlines go stale fast; the report-level news cache (news_ttl_minutes)
    # is the authority, this is just a floor on repeat HTTP calls.
    "stock_news": 45 * 60.0,
}

#: FMP vs Yahoo consensus targets diverging by more than this fraction of
#: price flags the row "targets-disagree" (§9.6 cross-validation).
TARGET_DISAGREEMENT_THRESHOLD = 0.10


class FmpError(FundAnalyzerError):
    """Base for FMP-specific failures (distinct from Yahoo errors)."""


class FmpAuthError(FmpError):
    """401 — FMP key missing/invalid."""


class FmpQuotaError(FmpError):
    """429 or credit exhaustion — FMP rate/credit limit hit."""


class FmpPlanGatedError(FmpError):
    """403 — endpoint requires a higher FMP plan."""


AUTH_MESSAGE = "FMP key missing/invalid — set fmp_api_key in config.json or FMP_API_KEY."
QUOTA_MESSAGE = "FMP rate/credit limit hit — wait, or see your FMP plan limits."


class FmpClient:
    """Throttled, cached, sanitizing FMP HTTP client (the ONLY request path)."""

    def __init__(
        self,
        api_key: str,
        cache: CacheLike | None = None,
        rate_limit_per_min: int = 30,
        ttls: dict[str, float] | None = None,
        fetcher: Callable[[str], bytes] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._min_interval = 60.0 / max(1, rate_limit_per_min)
        self._ttls = dict(DEFAULT_TTLS)
        if ttls:
            self._ttls.update(ttls)
        self._fetch = fetcher if fetcher is not None else self._download
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._last_call = 0.0
        self.call_count = 0  # network calls actually made (cost accounting)
        self._plan_gated: set[str] = set()  # endpoints disabled for session

    # -- availability --------------------------------------------------------

    def available(self) -> bool:
        """True when a key is configured (not a validity guarantee)."""
        return bool(self._api_key)

    def is_plan_gated(self, endpoint: str) -> bool:
        """True when this session saw a plan-gated 403 for ``endpoint``."""
        return endpoint in self._plan_gated

    # -- shared request path -------------------------------------------------

    def _sanitize(self, text: str) -> str:
        """Scrub the API key from any outbound string (logs, errors).

        Redacts the raw key AND its url-encoded form (the request URL carries the
        key encoded, so an echoed query would otherwise leak it), plus any
        key-shaped ``apikey=``/token substring as a safety net (T1).
        """
        import urllib.parse

        from ..security import redact_secrets

        out = redact_secrets(text, extra=self._api_key or None)
        if self._api_key:  # also the url-encoded form the request URL carries
            out = out.replace(urllib.parse.quote(self._api_key, safe=""), "***")
        return out

    def _get(
        self, endpoint: str, cache_suffix: str, **params: Any
    ) -> Any | None:
        """Fetch one endpoint through throttle+cache; returns parsed JSON.

        Returns None for plan-gated endpoints (one-time notice already
        logged) and for empty coverage. Raises :class:`FmpAuthError` /
        :class:`FmpQuotaError` for auth/limit conditions.
        """
        if not self.available():
            raise FmpAuthError(AUTH_MESSAGE)
        if endpoint in self._plan_gated:
            return None
        cache_key = f"fmp:{endpoint}:{cache_suffix}"
        ttl = self._ttls.get(endpoint, QUOTE_TTL)
        cached = self._cache.get(cache_key, ttl)
        if cached is not None:
            return cached.get("data")

        query = dict(params)
        query["apikey"] = self._api_key
        url = f"{BASE_URL}{ENDPOINTS[endpoint]}?{urllib.parse.urlencode(query)}"

        with self._lock:  # throttle: one call per min_interval, process-wide
            now = self._clock()
            wait = self._min_interval - (now - self._last_call)
            if wait > 0:
                self._sleep(wait)
            self._last_call = self._clock()
            self.call_count += 1
        try:
            raw = self._fetch(url)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read(300).decode(errors="replace")
            except Exception:  # noqa: BLE001
                pass
            detail = self._sanitize(f"{exc.code} {body}")
            if exc.code == 401:
                raise FmpAuthError(AUTH_MESSAGE) from None
            if exc.code == 429:
                raise FmpQuotaError(QUOTA_MESSAGE) from None
            if exc.code == 403:
                # Plan gating: disable this endpoint for the session with a
                # one-time notice; the sub-score degrades to n/a (§2).
                self._plan_gated.add(endpoint)
                log.warning(
                    "FMP endpoint %s is gated by your plan — its signal is "
                    "disabled for this session (%s)",
                    endpoint,
                    detail,
                )
                return None
            log.debug("FMP %s failed: %s", endpoint, detail)
            return None
        except Exception as exc:  # network trouble → per-symbol n/a
            log.debug("FMP %s unreachable: %s", endpoint, self._sanitize(str(exc)))
            return None

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.debug("FMP %s returned non-JSON", endpoint)
            return None
        # FMP signals plan/credit problems in-body on some plans.
        if isinstance(data, dict) and "Error Message" in data:
            message = self._sanitize(str(data["Error Message"]))
            lowered = message.lower()
            if "invalid api key" in lowered:
                raise FmpAuthError(AUTH_MESSAGE)
            if "limit" in lowered:
                raise FmpQuotaError(QUOTA_MESSAGE)
            log.debug("FMP %s error body: %s", endpoint, message)
            return None
        # NEVER cache failures; cache successful payloads only.
        self._cache.set(cache_key, {"data": data})
        return data

    def _download(self, url: str) -> bytes:
        request = urllib.request.Request(
            url, headers={"User-Agent": "FundAnalyzer/3.0"}
        )
        context = _ssl_context()
        with urllib.request.urlopen(request, timeout=30, context=context) as resp:
            return resp.read()

    # -- capability methods (§2) --------------------------------------------

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        """Price + analyst consensus target (median preferred, mean fallback)."""
        quote_rows = self._get("quote", symbol, symbol=symbol)
        target_rows = self._get("price_target", symbol, symbol=symbol)
        quote = _first(quote_rows)
        target = _first(target_rows)
        if quote is None and target is None:
            return None
        result: dict[str, Any] = {"symbol": symbol}
        if quote:
            result["price"] = _num(quote.get("price"))
            result["price_avg_200"] = _num(quote.get("priceAvg200"))
            result["market_cap"] = _num(quote.get("marketCap"))
        if target:
            result["target_median"] = _num(target.get("targetMedian"))
            result["target_mean"] = _num(target.get("targetConsensus"))
            result["target_high"] = _num(target.get("targetHigh"))
            result["target_low"] = _num(target.get("targetLow"))
        return result

    def get_analyst_grades(self, symbol: str) -> dict[str, Any] | None:
        """Buy/hold/sell mix + consensus label.

        Fields sourced from FMP's TipRanks partnership are passed through
        under ``tipranks_*`` keys and labeled as sourced — we never invent
        analyst accuracy numbers of our own (§1.5).
        """
        rows = self._get("grades", symbol, symbol=symbol)
        row = _first(rows)
        if row is None:
            return None
        result = {
            "symbol": symbol,
            "strong_buy": _int(row.get("strongBuy")),
            "buy": _int(row.get("buy")),
            "hold": _int(row.get("hold")),
            "sell": _int(row.get("sell")),
            "strong_sell": _int(row.get("strongSell")),
            "consensus": row.get("consensus"),
        }
        for key, value in row.items():
            if "tipranks" in str(key).lower():
                result[f"tipranks_{key}"] = value  # labeled pass-through
        return result

    def get_insider_stats(self, symbol: str, months: int = 6) -> dict[str, Any] | None:
        """Aggregated Form-4 insider activity over ``months`` (quarterly rows).

        Prefers the statistics endpoint; if that is plan-gated, aggregates
        the raw insider-trades feed instead.
        """
        rows = self._get("insider_stats", symbol, symbol=symbol)
        if rows:
            quarters = max(1, round(months / 3))
            take = list(rows)[:quarters]
            buys = sum(_int(r.get("acquiredTransactions")) or 0 for r in take)
            sells = sum(_int(r.get("disposedTransactions")) or 0 for r in take)
            bought = sum(_num(r.get("totalAcquired")) or 0.0 for r in take)
            sold = sum(_num(r.get("totalDisposed")) or 0.0 for r in take)
            as_of = take[0].get("year"), take[0].get("quarter")
            return {
                "symbol": symbol,
                "buy_count": buys,
                "sell_count": sells,
                "buy_volume": bought,  # shares (statistics endpoint unit)
                "sell_volume": sold,
                "window_months": quarters * 3,
                "as_of": f"{as_of[0]}Q{as_of[1]}" if all(as_of) else None,
                "source": "fmp:insider_stats",
            }
        if self.is_plan_gated("insider_stats"):
            raw = self._get("insider_search", symbol, symbol=symbol, limit=500)
            if raw:
                cutoff_days = months * 31
                import datetime as _dt

                today = _dt.date.today()
                buys = sells = 0
                bought = sold = 0.0
                for r in raw:
                    date = str(r.get("transactionDate") or "")[:10]
                    try:
                        age = (today - _dt.date.fromisoformat(date)).days
                    except ValueError:
                        continue
                    if age > cutoff_days:
                        continue
                    shares = _num(r.get("securitiesTransacted")) or 0.0
                    price = _num(r.get("price")) or 0.0
                    usd = shares * price
                    if str(r.get("acquisitionOrDisposition") or r.get("transactionType") or "").upper().startswith(("A", "P")):
                        buys += 1
                        bought += usd
                    else:
                        sells += 1
                        sold += usd
                if buys or sells:
                    return {
                        "symbol": symbol,
                        "buy_count": buys,
                        "sell_count": sells,
                        "buy_volume": bought,  # USD (raw-feed unit)
                        "sell_volume": sold,
                        "window_months": months,
                        "as_of": None,
                        "source": "fmp:insider_search",
                    }
        return None

    def get_institutional(self, symbol: str) -> dict[str, Any] | None:
        """Latest 13F position summary + QoQ holder change (quarterly, ~45d lag)."""
        rows = self._get("institutional", symbol, symbol=symbol)
        row = _first(rows)
        if row is None:
            return None
        investors = _int(row.get("investorsHolding"))
        prev = _int(row.get("lastInvestorsHolding"))
        if prev is None and investors is not None:
            change = _int(row.get("investorsHoldingChange"))
            prev = investors - change if change is not None else None
        return {
            "symbol": symbol,
            "investors": investors,
            "investors_prev": prev,
            "ownership_pct": _num(row.get("ownershipPercent")),
            "as_of": row.get("date"),
        }

    def get_profile(self, symbol: str) -> dict[str, Any] | None:
        """Company identity: name, description, logo URL, exchange, sector,
        industry, market cap, currency, beta, 52-week range (§1). None if the
        endpoint is unavailable (graceful degradation)."""
        row = _first(self._get("profile", symbol, symbol=symbol))
        if row is None:
            return None
        return {
            "symbol": symbol, "name": row.get("companyName"), "description": row.get("description"),
            "logo_url": row.get("image"), "exchange": row.get("exchangeShortName") or row.get("exchange"),
            "sector": row.get("sector"), "industry": row.get("industry"),
            "market_cap": _num(row.get("mktCap") or row.get("marketCap")),
            "price": _num(row.get("price")), "changes": _num(row.get("changes")),
            "currency": row.get("currency"), "beta": _num(row.get("beta")),
            "range_52w": row.get("range"), "avg_volume": _num(row.get("volAvg") or row.get("averageVolume")),
            "shares_outstanding": _num(row.get("sharesOutstanding")),
            "last_dividend": _num(row.get("lastDiv") or row.get("lastDividend")),
            "is_etf": bool(row.get("isEtf")), "is_fund": bool(row.get("isFund")),
            "country": row.get("country"), "website": row.get("website"),
        }

    def get_logo_bytes(self, symbol: str, logo_url: str | None = None) -> bytes | None:  # pragma: no cover - network
        """Fetch the company logo image bytes (for base64 embedding). None on 404."""
        url = logo_url or (self.get_profile(symbol) or {}).get("logo_url")
        if not url:
            return None
        try:
            import urllib.request

            with urllib.request.urlopen(url, timeout=10) as resp:
                if resp.status == 200:
                    data = resp.read()
                    return data or None
        except Exception:
            log.debug("logo fetch failed for %s", symbol, exc_info=True)
        return None

    def get_peers(self, symbol: str) -> list[str] | None:
        """Peer symbols via FMP's stock-peers endpoint (§5.2). None if gated."""
        row = _first(self._get("stock_peers", symbol, symbol=symbol))
        if row is None:
            return None
        peers = row.get("peersList") or row.get("peers") or []
        return [str(p).upper() for p in peers if p] or None

    def get_earnings(self, symbol: str) -> dict[str, Any] | None:
        """5-year revenue/EPS history, recent EPS surprises, and next earnings
        date (§6.2). Any missing piece → omitted; None if nothing available."""
        income = self._get("income_statement", symbol, symbol=symbol, limit=5) or []
        history = [{"date": r.get("date"), "revenue": _num(r.get("revenue")),
                    "eps": _num(r.get("epsdiluted") or r.get("eps") or r.get("epsDiluted"))}
                   for r in income if isinstance(r, dict)]
        # /stable/earnings: past rows carry epsActual; future rows have nulls.
        rows = self._get("earnings", symbol, symbol=symbol) or []
        rows = rows if isinstance(rows, list) else []
        surprise_rows, next_date = [], None
        for r in rows:
            if not isinstance(r, dict):
                continue
            actual = _num(r.get("epsActual"))
            estimated = _num(r.get("epsEstimated"))
            if actual is None:
                # Future/unreported quarter → candidate next earnings date.
                if r.get("date") and next_date is None:
                    next_date = r.get("date")
                continue
            surprise_rows.append({"date": r.get("date"), "actual": actual, "estimated": estimated})
        surprise_rows = surprise_rows[:8]
        if not history and not surprise_rows and not next_date:
            return None
        return {"history": list(reversed(history)), "surprises": surprise_rows, "next_date": next_date}

    def get_key_metrics(self, symbol: str) -> dict[str, Any] | None:
        """Extended key figures for §6.1, merged from key-metrics + ratios and
        mapped to canonical names. Every field is optional (n/a-safe downstream).

        FMP field names drift across plans/versions, so each canonical key tries
        several source names via :func:`_pick`.
        """
        km = _first(self._get("key_metrics", symbol, symbol=symbol, limit=1)) or {}
        ra = _first(self._get("ratios", symbol, symbol=symbol, limit=1)) or {}
        if not km and not ra:
            return None

        def pick(*names: str) -> float | None:
            for src in (km, ra):
                for name in names:
                    if name in src and src[name] is not None:
                        return _num(src[name])
            return None

        figures = {
            "enterprise_value": pick("enterpriseValue"),
            "pe": pick("peRatio", "priceToEarningsRatio"),
            "peg": pick("pegRatio", "priceToEarningsGrowthRatio", "forwardPriceToEarningsGrowthRatio"),
            "pb": pick("pbRatio", "priceToBookRatio"),
            "ps": pick("priceToSalesRatio", "priceToSalesRatioTTM"),
            "ev_ebitda": pick("evToEBITDA", "enterpriseValueOverEBITDA", "enterpriseValueMultiple"),
            "gross_margin": pick("grossProfitMargin", "grossProfitMarginTTM"),
            "operating_margin": pick("operatingProfitMargin", "operatingIncomeMargin"),
            "net_margin": pick("netProfitMargin", "netIncomeMargin"),
            "roe": pick("returnOnEquity", "roe"),
            "roa": pick("returnOnAssets", "roa"),
            "debt_equity": pick("debtToEquityRatio", "debtToEquity"),
            "current_ratio": pick("currentRatio"),
            "fcf_yield": pick("freeCashFlowYield"),
            "dividend_yield": pick("dividendYield"),
            "payout_ratio": pick("dividendPayoutRatio", "payoutRatio"),
        }
        figures = {k: v for k, v in figures.items() if v is not None}
        if km.get("date") or ra.get("date"):
            figures["as_of"] = km.get("date") or ra.get("date")
        return figures or None

    def get_dividends(self, symbol: str, limit: int = 8) -> dict[str, Any] | None:
        """Recent dividend history → most-recent ex-date + a payer flag (§9).

        None when the endpoint is empty; ``{"pays": False}`` is never fabricated
        here — a non-payer simply yields no rows and the caller states that.
        """
        rows = self._get("dividends", symbol, symbol=symbol, limit=limit) or []
        rows = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
        if not rows:
            return None
        recent = rows[0]
        return {
            "ex_date": recent.get("date") or recent.get("recordDate"),
            "last_dividend": _num(recent.get("dividend") or recent.get("adjDividend")),
            "frequency": recent.get("frequency"),
            "history": [{"date": r.get("date"), "dividend": _num(r.get("dividend") or r.get("adjDividend"))}
                        for r in rows],
        }

    def get_stock_news(self, symbol: str, limit: int = 24) -> list[dict[str, Any]] | None:
        """Recent news INDEX rows for one symbol (§B1) — never article pages.

        Returns the provider's rows untouched; :mod:`providers.news` decides
        which four fields survive into the report. This method never follows the
        ``url`` it returns: only FMP's own index endpoint is called, so no
        publisher's page is fetched or scraped.
        """
        rows = self._get("stock_news", f"{symbol}:{limit}", symbols=symbol, limit=limit)
        if not isinstance(rows, list):
            return None
        return [r for r in rows if isinstance(r, dict)] or None

    def get_fundamentals(self, symbol: str) -> dict[str, Any] | None:
        """Key ratios for scoring/screener + sector (valuation-seam data)."""
        ratios = _first(self._get("ratios", symbol, symbol=symbol, limit=1))
        metrics = _first(self._get("key_metrics", symbol, symbol=symbol, limit=1))
        profile = _first(self._get("profile", symbol, symbol=symbol))
        if ratios is None and metrics is None and profile is None:
            return None
        ratios = ratios or {}
        metrics = metrics or {}
        profile = profile or {}
        return {
            "symbol": symbol,
            "pe": _num(ratios.get("priceToEarningsRatio")),
            "peg": _num(ratios.get("priceToEarningsGrowthRatio")),
            "gross_margin": _num(ratios.get("grossProfitMargin")),
            "net_margin": _num(ratios.get("netProfitMargin")),
            "debt_equity": _num(ratios.get("debtToEquityRatio")),
            "roe": _num(metrics.get("returnOnEquity")),
            "revenue_growth": _num(metrics.get("revenueGrowth")),
            "sector": profile.get("sector"),
            "as_of": ratios.get("date") or metrics.get("date"),
        }

    def screen(self, criteria: dict[str, Any]) -> list[dict[str, Any]]:
        """Thin wrapper over FMP's company screener (server-side pre-filter)."""
        suffix = urllib.parse.urlencode(sorted(criteria.items()))
        rows = self._get("screener", suffix or "all", **criteria)
        return list(rows) if isinstance(rows, list) else []


# --- helpers -----------------------------------------------------------------


def _first(rows: Any) -> dict[str, Any] | None:
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    if isinstance(rows, dict):
        return rows
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None else None


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # pragma: no cover
        return ssl.create_default_context()


# --- v2 targets-provider adapter (§2 / §9.6) ---------------------------------


class FmpQuoteProvider:
    """Provider that serves price/targets from FMP, falling back to Yahoo.

    Everything except quotes delegates to the wrapped Yahoo provider (fund
    type, holdings, options, sectors ride along on the Yahoo quote when FMP
    lacks them). With ``cross_validate=True`` (targets chain lists both
    sources) the Yahoo target is also fetched and a divergence beyond
    :data:`TARGET_DISAGREEMENT_THRESHOLD` of price flags the row
    ``targets-disagree``.
    """

    def __init__(self, client: FmpClient, yahoo: Any, cross_validate: bool = False) -> None:
        self._client = client
        self._yahoo = yahoo
        self._cross_validate = cross_validate

    # Delegations — Yahoo remains the source for non-target capabilities.
    def get_fund_type(self, ticker: str) -> str | None:
        return self._yahoo.get_fund_type(ticker)

    def get_holdings(self, ticker: str) -> list[Holding]:
        return self._yahoo.get_holdings(ticker)

    def get_holdings_as_of(self, ticker: str) -> str | None:
        return self._yahoo.get_holdings_as_of(ticker)

    def get_expected_move(self, symbol: str) -> tuple[float, str] | None:
        return self._yahoo.get_expected_move(symbol)

    def get_multiples(self, symbol: str) -> dict[str, Any] | None:
        return self._yahoo.get_multiples(symbol)

    def get_quote(self, symbol: str) -> UpsideQuote:
        """Yahoo quote enriched/overridden by FMP consensus targets.

        The Yahoo quote is fetched first (it carries sector/PE/analyst count
        that FMP's quote lacks); FMP's consensus target then REPLACES the
        Yahoo target when available. On any FMP failure the Yahoo quote
        passes through untouched — v1/v2 behavior intact (§9.7).
        """
        quote = self._yahoo.get_quote(symbol)
        try:
            fmp = self._client.get_quote(quote.resolved_symbol or symbol)
        except FmpError as exc:
            log.debug("FMP targets unavailable for %s: %s", symbol, exc)
            return quote
        if not fmp:
            return quote
        yahoo_target = quote.target
        median = fmp.get("target_median")
        mean = fmp.get("target_mean")
        if median is not None and median > 0:
            quote.target, quote.target_stat = median, "median"
        elif mean is not None and mean > 0:
            quote.target, quote.target_stat = mean, "mean"
        for field, key in (("target_low", "target_low"), ("target_high", "target_high")):
            value = fmp.get(key)
            if value is not None and value > 0:
                setattr(quote, field, value)
        if quote.price is None:
            price = fmp.get("price")
            if price is not None and price > 0:
                quote.price = price
        if (
            self._cross_validate
            and quote.target is not None
            and yahoo_target is not None
            and quote.price is not None
            and quote.price > 0
            and abs(quote.target - yahoo_target) / quote.price
            > TARGET_DISAGREEMENT_THRESHOLD
        ):
            if FLAG_TARGETS_DISAGREE not in quote.flags:
                quote.flags.append(FLAG_TARGETS_DISAGREE)
        return quote
