"""Yahoo Finance provider — the ONLY module in the project that imports yfinance.

Everything Yahoo-specific lives here: holdings-DataFrame schema drift,
percent-vs-fraction weights, dot→dash symbol retries, rate-limit backoff,
and the fragile ``Ticker.info`` surface. The parsing helpers are pure
functions over pandas objects so tests can exercise them with fabricated
DataFrames and zero network.

Live-schema note: developed and verified against yfinance 1.2.0, where
``funds_data.top_holdings`` returns columns ``['Name', 'Holding Percent']``
with fraction weights and symbols in the index. The alias/fallback logic
below is kept anyway because yfinance has renamed this column across
versions.
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import asdict
from typing import Any, Callable

import pandas as pd
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

from ..cache import HOLDINGS_TTL, QUOTE_TTL, CacheLike, NullCache
from ..core import (
    FundAnalyzerError,
    Holding,
    HoldingsUnavailableError,
    UpsideQuote,
    normalize_weights,
)
from .base import HoldingsResult

log = logging.getLogger(__name__)

#: Known names of the weight column across yfinance versions (§ schema drift).
WEIGHT_COLUMN_ALIASES = ("Holding Percent", "holdingPercent", "Weight", "% Assets")

#: Backoff schedule after a rate-limit style failure: 3 retries at 1s, 2s, 4s.
BACKOFF_DELAYS = (1.0, 2.0, 4.0)

BLOCKED_MESSAGE = (
    "Yahoo blocked the request — wait a minute, or `pip install -U yfinance`."
)

#: Status codes matched as whole numbers — a bare substring check would
#: misread a 404 for symbol 4013.T ("401" inside "4013") as a block.
_BLOCK_STATUS_RE = re.compile(r"\b(?:401|403|429)\b")

#: Textual markers that identify a Yahoo block/throttle in an exception.
_BLOCK_TEXT_MARKERS = (
    "unauthorized",
    "forbidden",
    "too many requests",
    "rate limit",
    "rate-limit",
)


class YahooBlockedError(FundAnalyzerError):
    """Yahoo returned 401/403/429 (or similar) even after backoff."""


def is_blocked_error(exc: BaseException) -> bool:
    """True if ``exc`` looks like a Yahoo block/throttle (401/403/429)."""
    if isinstance(exc, (YFRateLimitError, YahooBlockedError)):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    if _BLOCK_STATUS_RE.search(text):
        return True
    return any(marker in text for marker in _BLOCK_TEXT_MARKERS)


def with_backoff(
    fn: Callable[[], Any],
    what: str,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Call ``fn``; on rate-limit style failures retry after 1s, 2s, 4s.

    Non-block errors (404s, parse errors, …) propagate immediately —
    retrying them just burns time. After the final failed retry raises
    :class:`YahooBlockedError` with an actionable message.
    """
    for attempt in range(len(BACKOFF_DELAYS) + 1):
        try:
            return fn()
        except Exception as exc:
            if not is_blocked_error(exc):
                raise
            if attempt == len(BACKOFF_DELAYS):
                raise YahooBlockedError(BLOCKED_MESSAGE) from exc
            delay = BACKOFF_DELAYS[attempt]
            log.warning(
                "Yahoo throttled %s — retrying in %.0fs (attempt %d/%d)",
                what,
                delay,
                attempt + 1,
                len(BACKOFF_DELAYS),
            )
            sleep(delay)


# --- Pure parsing helpers (offline-testable) -------------------------------


def resolve_weight_column(df: pd.DataFrame) -> str:
    """Find the holdings weight column despite yfinance schema drift.

    Resolution order: known aliases first; then the first numeric column
    whose maximum value lies in ``(0, 100]`` (covers both fraction- and
    percent-scaled weights under an unknown name). Raises
    :class:`HoldingsSchemaError` listing the actual columns if unresolved.
    """
    for alias in WEIGHT_COLUMN_ALIASES:
        if alias in df.columns:
            return alias
    for column in df.columns:
        series = df[column]
        if not pd.api.types.is_numeric_dtype(series):
            continue
        maximum = series.max(skipna=True)
        if maximum is not None and not pd.isna(maximum) and 0 < float(maximum) <= 100:
            return str(column)
    raise HoldingsSchemaError(
        "Could not identify a weight column in the holdings data; columns were "
        f"{list(df.columns)}. yfinance may have changed its schema — try "
        "`pip install -U yfinance`."
    )


class HoldingsSchemaError(FundAnalyzerError, ValueError):
    """The holdings DataFrame has no recognizable weight column."""


#: Yahoo's ``top_holdings`` returns up to ~10 rows for any real fund. A frame
#: with fewer than this is a transient/partial-data artifact (rate-limiting, a
#: half-populated funds_data), NOT a real concentrated fund — accepting it once
#: produced a confident +14% on 2 holdings AND poisoned the 24h holdings cache
#: with those 2 rows (the History cluster of "top 2" runs). Reject it instead, so
#: the analysis refuses-and-says-why rather than banking a wrong basis (A1).
YAHOO_TOP_HOLDINGS_MIN = 5


def parse_top_holdings(df: pd.DataFrame | None, ticker: str, *,
                       min_rows: int = YAHOO_TOP_HOLDINGS_MIN) -> list[Holding]:
    """Convert a raw ``top_holdings`` DataFrame into :class:`Holding` rows.

    Symbols come from the index (coerced to ``str``); weights are normalized
    to fractions. Raises :class:`HoldingsUnavailableError` for None/empty data,
    and for a degenerately-small frame (fewer than ``min_rows`` rows) — the
    latter is Yahoo returning partial data, which must not become a "valid"
    holdings basis or get cached (§A1).
    """
    if df is None or len(df) == 0:
        raise HoldingsUnavailableError(_unavailable_message(ticker))
    if 0 < len(df) < max(1, int(min_rows)):
        raise HoldingsUnavailableError(
            f"Yahoo returned only {len(df)} holding(s) for '{ticker}' — too few to "
            "analyze reliably (a real fund's top holdings number ~10; this is a "
            "transient/partial-data response). Not analyzed; retry shortly.")
    column = resolve_weight_column(df)
    raw_weights: list[float] = []
    for value in df[column].tolist():
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        raw_weights.append(0.0 if math.isnan(number) else number)
    weights = normalize_weights(raw_weights)

    names: list[str | None]
    if "Name" in df.columns:
        names = [str(n) if n is not None and not pd.isna(n) else None for n in df["Name"]]
    else:
        names = [None] * len(df)

    return [
        Holding(symbol=str(symbol).strip(), weight=weight, name=name)
        for symbol, weight, name in zip(df.index.tolist(), weights, names)
    ]


def _unavailable_message(ticker: str) -> str:
    return (
        f"No holdings data for '{ticker}'. The ticker may not exist, or Yahoo "
        "may not provide holdings for it (common for non-US funds and some "
        "mutual funds)."
    )


def dash_variant(symbol: str) -> str | None:
    """Return the ``.``→``-`` fallback symbol, or None when not applicable.

    Never applied blindly: international suffixes (``RIO.L``, ``7203.T``) are
    legitimate, so the caller only uses this after the original lookup fails.
    """
    if "." in symbol:
        variant = symbol.replace(".", "-")
        if variant != symbol:
            return variant
    return None


def _positive_number(value: Any) -> float | None:
    """Coerce ``value`` to a positive float, else None (bools rejected)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if math.isnan(value) or value <= 0:
        return None
    return float(value)


def _finite(value: Any) -> float | None:
    """Coerce to a finite float (0.0 allowed — option bids can be zero)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# --- Provider --------------------------------------------------------------


class YahooProvider:
    """:class:`~fund_analyzer.providers.base.Provider` backed by yfinance."""

    def __init__(
        self,
        cache: CacheLike | None = None,
        sleep: Callable[[float], None] = time.sleep,
        min_holdings: int = YAHOO_TOP_HOLDINGS_MIN,
    ) -> None:
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._sleep = sleep
        self._min_holdings = int(min_holdings)

    # -- fund type ----------------------------------------------------------

    def get_fund_type(self, ticker: str) -> str | None:
        """Return ``quoteType`` from ticker info, or None if undeterminable."""
        key = f"fundtype:{ticker}"
        cached = self._cache.get(key, HOLDINGS_TTL)
        if cached is not None:
            return cached.get("quoteType")
        try:
            info = self._fetch_info(ticker)
        except YahooBlockedError:
            raise
        except Exception:
            log.debug("info fetch failed for %s", ticker, exc_info=True)
            return None
        quote_type = info.get("quoteType")
        if isinstance(quote_type, str) and quote_type:
            self._cache.set(key, {"quoteType": quote_type})
            return quote_type
        return None

    # -- holdings -----------------------------------------------------------

    def get_holdings(self, ticker: str) -> list[Holding]:
        """Fetch and parse the fund's top holdings (weights as fractions)."""
        key = f"holdings:{ticker}"
        cached = self._cache.get(key, HOLDINGS_TTL)
        if cached is not None:
            return [Holding(**entry) for entry in cached]

        def fetch() -> pd.DataFrame | None:
            return yf.Ticker(ticker).funds_data.top_holdings

        try:
            df = with_backoff(fetch, what=f"holdings({ticker})", sleep=self._sleep)
        except (YahooBlockedError, FundAnalyzerError):
            raise
        except Exception as exc:
            log.debug("holdings fetch failed for %s", ticker, exc_info=True)
            raise HoldingsUnavailableError(_unavailable_message(ticker)) from exc

        holdings = parse_top_holdings(df, ticker, min_rows=self._min_holdings)
        self._cache.set(key, [asdict(h) for h in holdings])   # only reached if the floor passed
        return holdings

    def get_holdings_as_of(self, ticker: str) -> str | None:
        """Yahoo does not expose an as-of date for top holdings — always None.

        The report layer prints the fixed staleness note instead.
        """
        return None

    # -- quotes -------------------------------------------------------------

    def get_quote(self, symbol: str) -> UpsideQuote:
        """Fetch price/target data for one holding, with dot→dash fallback.

        The original symbol is always tried first; only when it yields
        neither a price nor a target does the ``.``→``-`` variant run
        (``BRK.B`` → ``BRK-B``). Results are cached for :data:`QUOTE_TTL`.
        Raises :class:`YahooBlockedError` if Yahoo throttles past backoff —
        the core loop turns that into a flagged row, not an abort.
        """
        key = f"quote:{symbol}"
        cached = self._cache.get(key, QUOTE_TTL)
        if cached is not None:
            return UpsideQuote(**cached)

        quote = self._fetch_quote_once(symbol)
        if quote.price is None and quote.target is None:
            variant = dash_variant(symbol)
            if variant is not None:
                log.debug("lookup failed for %s — retrying as %s", symbol, variant)
                retried = self._fetch_quote_once(variant)
                if retried.price is not None or retried.target is not None:
                    retried.symbol = symbol  # display the symbol the fund reported
                    retried.resolved_symbol = variant
                    quote = retried

        # A fully empty quote is indistinguishable from a transient network
        # failure swallowed inside _fetch_quote_once — caching it would serve
        # a poisoned "no data" row for QUOTE_TTL. Truly dataless symbols
        # (cash rows) are cheap to re-fetch, so only cache real signal.
        if (
            quote.price is not None
            or quote.target is not None
            or quote.quote_type is not None
        ):
            self._cache.set(key, asdict(quote))
        return quote

    # -- options (Mode C) ----------------------------------------------------

    #: Nearest listed expiry at least this many days out (shorter-dated
    #: straddles are too noisy for a screening figure).
    MIN_EXPIRY_DAYS = 25

    def get_expected_move(self, symbol: str) -> tuple[float, str] | None:
        """Options-implied expected move: ATM straddle / spot (±fraction).

        Method: nearest listed expiry ≥ 25 days out; ATM strike nearest to
        spot present on both sides; mids per :func:`core.option_mid` (zero
        bid → lastPrice fallback). Unoptionable/sparse names → None. Cached
        15 minutes — chains are slow, which is also why this is fetched only
        when Mode C is active.
        """
        from ..core import option_mid, straddle_expected_move

        key = f"impliedmove:{symbol}"
        cached = self._cache.get(key, QUOTE_TTL)
        if cached is not None:
            move, expiry = cached.get("move"), cached.get("expiry")
            return (move, expiry) if move is not None else None
        try:
            ticker = yf.Ticker(symbol)
            expiry = self._pick_expiry(ticker)
            if expiry is None:
                return None
            spot = _positive_number(
                (ticker.info or {}).get("regularMarketPrice")
            )
            if spot is None:
                try:
                    spot = _positive_number(ticker.fast_info.last_price)
                except Exception:
                    spot = None
            if spot is None:
                return None
            chain = ticker.option_chain(expiry)
            calls, puts = chain.calls, chain.puts
            strikes = sorted(
                set(calls["strike"].tolist()) & set(puts["strike"].tolist()),
                key=lambda s: abs(s - spot),
            )
            if not strikes:
                return None
            atm = strikes[0]
            call_row = calls[calls["strike"] == atm].iloc[0]
            put_row = puts[puts["strike"] == atm].iloc[0]
            call_mid = option_mid(
                _finite(call_row.get("bid")),
                _finite(call_row.get("ask")),
                _finite(call_row.get("lastPrice")),
            )
            put_mid = option_mid(
                _finite(put_row.get("bid")),
                _finite(put_row.get("ask")),
                _finite(put_row.get("lastPrice")),
            )
            move = straddle_expected_move(call_mid, put_mid, spot)
            if move is None:
                return None
            self._cache.set(key, {"move": move, "expiry": expiry})
            return move, expiry
        except Exception:
            log.debug("option chain unavailable for %s", symbol, exc_info=True)
            return None

    def _pick_expiry(self, ticker: Any) -> str | None:
        """Nearest expiry ≥ MIN_EXPIRY_DAYS out; None for unoptionable names."""
        import datetime as _dt

        try:
            expiries = list(ticker.options or ())
        except Exception:
            return None
        today = _dt.date.today()
        for expiry in expiries:  # yfinance returns these sorted ascending
            try:
                date = _dt.datetime.strptime(expiry, "%Y-%m-%d").date()
            except ValueError:
                continue
            if (date - today).days >= self.MIN_EXPIRY_DAYS:
                return expiry
        return None

    def get_multiples(self, symbol: str) -> dict[str, Any] | None:
        """SEAM (§5.1): historical-multiple percentiles for valuation mode.

        Yahoo free data has no usable multiple history; the cross-sectional
        PEs already ride on :meth:`get_quote`. A paid fundamentals provider
        (e.g. FMP) implements this to return true historical percentiles —
        by design, without touching core.py.
        """
        return None

    # -- internals ----------------------------------------------------------

    def _fetch_info(self, symbol: str) -> dict[str, Any]:
        """Fetch ``Ticker.info`` with backoff; empty dict on missing data."""
        def fetch() -> dict[str, Any]:
            return yf.Ticker(symbol).info or {}

        return with_backoff(fetch, what=f"info({symbol})", sleep=self._sleep)

    def _fetch_quote_once(self, symbol: str) -> UpsideQuote:
        """One lookup attempt for one symbol, no punctuation fallback.

        INVARIANT (currency consistency): price and target are both read
        from this single ``yf.Ticker`` object, so they always refer to the
        same listing and therefore the same currency. Never mix a holding's
        ADR price with a home-listing target.
        """
        ticker = yf.Ticker(symbol)

        info: dict[str, Any] = {}
        try:
            info = with_backoff(
                lambda: ticker.info or {}, what=f"info({symbol})", sleep=self._sleep
            )
        except YahooBlockedError:
            raise
        except Exception:
            # Missing/broken info is a per-symbol condition, not a run-killer.
            log.debug("info unavailable for %s", symbol, exc_info=True)

        quote_type = info.get("quoteType")
        if not isinstance(quote_type, str) or not quote_type:
            quote_type = None

        # Price resolution order: currentPrice → regularMarketPrice →
        # fast_info.last_price.
        price: float | None = None
        for field in ("currentPrice", "regularMarketPrice"):
            price = _positive_number(info.get(field))
            if price is not None:
                break
        if price is None:
            try:
                price = _positive_number(ticker.fast_info.last_price)
            except Exception:
                log.debug("fast_info unavailable for %s", symbol, exc_info=True)

        # Target: prefer analyst_price_targets (median over mean), then the
        # legacy info fields.
        median = mean = low = high = None
        try:
            targets = ticker.analyst_price_targets
            if isinstance(targets, dict):
                median = _positive_number(targets.get("median"))
                mean = _positive_number(targets.get("mean"))
                low = _positive_number(targets.get("low"))
                high = _positive_number(targets.get("high"))
        except Exception:
            log.debug("analyst_price_targets unavailable for %s", symbol, exc_info=True)
        if median is None:
            median = _positive_number(info.get("targetMedianPrice"))
        if mean is None:
            mean = _positive_number(info.get("targetMeanPrice"))
        if low is None:
            low = _positive_number(info.get("targetLowPrice"))
        if high is None:
            high = _positive_number(info.get("targetHighPrice"))

        target: float | None
        target_stat: str | None
        if median is not None:
            target, target_stat = median, "median"
        elif mean is not None:
            target, target_stat = mean, "mean"
        else:
            target, target_stat = None, None

        n_analysts: int | None = None
        raw_count = info.get("numberOfAnalystOpinions")
        if isinstance(raw_count, (int, float)) and not isinstance(raw_count, bool):
            if not math.isnan(raw_count) and raw_count >= 0:
                n_analysts = int(raw_count)

        currency = info.get("currency")
        if not isinstance(currency, str) or not currency:
            currency = None

        sector = info.get("sector")
        if not isinstance(sector, str) or not sector:
            sector = None

        return UpsideQuote(
            symbol=symbol,
            price=price,
            target=target,
            n_analysts=n_analysts,
            quote_type=quote_type,
            target_stat=target_stat,
            target_low=low,
            target_high=high,
            currency=currency,
            resolved_symbol=symbol,
            sector=sector,
            trailing_pe=_positive_number(info.get("trailingPE")),
            forward_pe=_positive_number(info.get("forwardPE")),
            market_cap=_positive_number(info.get("marketCap")),
        )


class YahooTopHoldingsProvider:
    """`HoldingsProvider` adapter over :class:`YahooProvider` top-10 data.

    The terminal source in the holdings chain: unlike issuer sources it
    RAISES (with the human-readable §3.5 message) instead of returning None,
    because there is nothing left to fall back to.
    """

    name = "yahoo-top10"

    def __init__(self, provider: YahooProvider) -> None:
        self._provider = provider

    def covers(self, ticker: str) -> bool:
        """Yahoo nominally covers everything — never triggers a fallback note."""
        return True

    def fetch(self, ticker: str) -> HoldingsResult | None:
        """Return top-10 holdings; raises HoldingsUnavailableError on failure."""
        holdings = self._provider.get_holdings(ticker)
        if not holdings:
            raise HoldingsUnavailableError(_unavailable_message(ticker))
        return HoldingsResult(
            holdings=holdings,
            source="Yahoo top-10",
            full=False,
            as_of=self._provider.get_holdings_as_of(ticker),
        )
