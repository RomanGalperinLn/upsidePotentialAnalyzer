"""Market-data provider for the v4 research report: history, dividends,
extended fundamentals, and fund metadata.

Lives beside :mod:`fund_analyzer.providers.yahoo` (which owns quotes and
holdings) rather than inside it: the report needs a distinct, heavier set of
capabilities and keeping them separate keeps each module readable. Same rules
apply — this is the only place these network calls happen, everything is
cached, and nothing here computes analytics (that is
:mod:`fund_analyzer.analytics`, which is pure).

Live-behavior notes (verified 2026-07-20, yfinance 1.2.0) — each of these
would silently produce wrong numbers if assumed rather than checked:

* ``history(auto_adjust=False)`` returns BOTH raw ``Close`` and dividend/
  split-adjusted ``Adj Close``. The report uses ``Adj Close`` as the
  total-return series (§4.1) and keeps ``Close`` for price-return display.
* ``info["dividendYield"]`` is a PERCENT (AAPL 0.32 → 0.32%), while
  ``info["yield"]`` (ETFs) and ``info["trailingAnnualDividendYield"]`` are
  FRACTIONS. :func:`resolve_yield` handles each by its known fixed unit —
  a magnitude heuristic cannot work here, since a 0.32% yield and a 0.32
  fraction are indistinguishable by size.
* ETFs report ``trailingAnnualDividendRate = 0.0`` even when they distribute
  (SCHD does), so trailing-12M income is summed from the actual ``dividends``
  series instead of trusting that field.
* ``info["totalAssets"]`` is fund AUM, not a balance-sheet figure — it is
  ``None`` for equities. Equity-to-assets is therefore derived as ROA/ROE
  (algebraically exact for a common period), avoiding a balance-sheet call.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from typing import Any, Callable

import pandas as pd
import yfinance as yf

from ..cache import CacheLike, NullCache

log = logging.getLogger(__name__)

#: Cache TTLs (seconds): daily-grain data is cached for a day.
HISTORY_TTL = 24 * 3600.0
FUNDAMENTALS_TTL = 24 * 3600.0
DIVIDEND_TTL = 24 * 3600.0
FUND_META_TTL = 24 * 3600.0


def resolve_yield(info: dict[str, Any], price: float | None = None) -> float | None:
    """Extract the dividend yield as a FRACTION from Yahoo's mixed-unit fields.

    Field units verified live across AAPL/MSFT/NVDA/KO/XOM/SCHD/XLK/SPY on
    2026-07-20 — each field has a FIXED unit, so no magnitude heuristic is
    used (and none would work):

    * ``yield`` — fraction, ETFs only (SCHD 0.033 = 3.3%).
    * ``dividendYield`` — **always a percent**, equities and ETFs alike
      (AAPL 0.32 = 0.32%, KO 2.60 = 2.60%). A "divide only if > 1" guess
      silently turns AAPL's 0.32% into 32%, which is how a tech fund ends up
      claiming a 43% weighted yield.
    * ``dividendRate / price`` — derived fraction, reliable for equities.
    * ``trailingAnnualDividendYield`` — fraction but unreliable (NVDA
      reports 0.000193 against a true ~0.49%; SCHD reports 0.0), so it is a
      last resort only.
    """
    etf_yield = _num(info.get("yield"))
    if etf_yield is not None and etf_yield >= 0:
        return etf_yield
    percent = _num(info.get("dividendYield"))
    if percent is not None and percent >= 0:
        return percent / 100.0
    rate = _num(info.get("dividendRate"))
    reference = _num(price)
    if rate is not None and reference and reference > 0:
        return rate / reference
    trailing = _num(info.get("trailingAnnualDividendYield"))
    if trailing is not None and trailing > 0:
        return trailing
    return None


def _num(value: Any) -> float | None:
    """Finite float or None (bools and NaN rejected)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _series_to_records(series: pd.Series) -> list[dict[str, Any]]:
    """Date-indexed Series → JSON-cacheable [{date, value}] records."""
    records: list[dict[str, Any]] = []
    for index, value in series.items():
        number = _num(value)
        if number is None:
            continue
        records.append({"date": str(index)[:10], "value": number})
    return records


def records_to_series(records: list[dict[str, Any]]) -> pd.Series:
    """Inverse of :func:`_series_to_records`; empty input → empty Series."""
    if not records:
        return pd.Series(dtype="float64")
    frame = pd.DataFrame(records)
    series = pd.Series(
        frame["value"].astype(float).values,
        index=pd.to_datetime(frame["date"]),
    )
    return series.sort_index()


class MarketDataProvider:
    """Price history, dividends, fundamentals, and fund meta (yfinance)."""

    def __init__(
        self,
        cache: CacheLike | None = None,
        ticker_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._ticker = ticker_factory if ticker_factory is not None else yf.Ticker
        self.call_count = 0

    # -- price history -------------------------------------------------------

    def get_price_history(
        self, symbol: str, period: str = "5y", interval: str = "1d"
    ) -> dict[str, Any] | None:
        """Total-return and price-return series for ``symbol``.

        Returns ``{"total_return": Series, "price": Series, "currency": str,
        "as_of": "YYYY-MM-DD"}`` where ``total_return`` is dividend- and
        split-adjusted (``Adj Close``) and ``price`` is the raw close.
        None when the symbol has no usable history.
        """
        key = f"hist:{symbol}:{period}:{interval}"
        cached = self._cache.get(key, HISTORY_TTL)
        if cached is None:
            self.call_count += 1
            try:
                ticker = self._ticker(symbol)
                frame = ticker.history(
                    period=period, interval=interval, auto_adjust=False
                )
            except Exception:
                log.debug("history fetch failed for %s", symbol, exc_info=True)
                return None
            if frame is None or getattr(frame, "empty", True):
                return None
            adj_column = "Adj Close" if "Adj Close" in frame.columns else "Close"
            currency = None
            try:
                currency = (ticker.info or {}).get("currency")
            except Exception:  # noqa: BLE001 — currency is a disclosure nicety
                log.debug("currency unavailable for %s", symbol, exc_info=True)
            cached = {
                "total_return": _series_to_records(frame[adj_column]),
                "price": _series_to_records(frame["Close"]),
                "currency": currency,
                "adjusted_field": adj_column,
            }
            self._cache.set(key, cached)

        total = records_to_series(cached.get("total_return") or [])
        price = records_to_series(cached.get("price") or [])
        if total.empty:
            return None
        return {
            "symbol": symbol,
            "total_return": total,
            "price": price,
            "currency": cached.get("currency"),
            "adjusted_field": cached.get("adjusted_field"),
            "as_of": str(total.index[-1])[:10],
            "start": str(total.index[0])[:10],
        }

    # -- dividends -----------------------------------------------------------

    def get_dividends(self, symbol: str, price: float | None = None) -> dict[str, Any]:
        """Trailing-12M and indicated ("expected") annual dividends.

        Always returns a dict — a genuine non-payer is an explicit zero, not
        ``n/a`` (§7.1). ``available`` distinguishes "no data at all" from
        "pays nothing".
        """
        key = f"div:{symbol}"
        cached = self._cache.get(key, DIVIDEND_TTL)
        if cached is None:
            self.call_count += 1
            payload: dict[str, Any] = {"available": False}
            try:
                ticker = self._ticker(symbol)
                info = ticker.info or {}
                dividends = ticker.dividends
                trailing_12m = 0.0
                growth_years = None
                if dividends is not None and not getattr(dividends, "empty", True):
                    cutoff = pd.Timestamp.now(tz=dividends.index.tz) - pd.Timedelta(days=365)
                    recent = dividends[dividends.index >= cutoff]
                    trailing_12m = float(recent.sum()) if len(recent) else 0.0
                    growth_years = _dividend_growth_streak(dividends)
                # Indicated ("expected") annual rate: equities publish
                # dividendRate; ETFs leave it None and publish a yield instead.
                indicated = _num(info.get("dividendRate"))
                quote_price = (
                    _num(info.get("currentPrice"))
                    or _num(info.get("regularMarketPrice"))
                    or _num(info.get("navPrice"))
                )
                yield_fraction = resolve_yield(info, quote_price)
                payload = {
                    "available": True,
                    "symbol": symbol,
                    "trailing_12m": trailing_12m,
                    "indicated_annual": indicated,
                    "yield": yield_fraction,
                    "payout_ratio": _num(info.get("payoutRatio")),
                    "growth_years": growth_years,
                    "quote_type": info.get("quoteType"),
                }
            except Exception:
                log.debug("dividend fetch failed for %s", symbol, exc_info=True)
            if payload.get("available"):
                self._cache.set(key, payload)
            cached = payload

        result = dict(cached)
        # Fill whichever of (rate, yield) is missing from the other.
        reference_price = _num(price)
        if result.get("indicated_annual") is None:
            if result.get("yield") is not None and reference_price:
                result["indicated_annual"] = result["yield"] * reference_price
                result["indicated_source"] = "derived from quoted yield × price"
            elif result.get("trailing_12m") is not None:
                result["indicated_annual"] = result["trailing_12m"]
                result["indicated_source"] = "trailing 12M (no indicated rate published)"
        else:
            result["indicated_source"] = "issuer/company declared rate"
        if result.get("yield") is None and reference_price:
            rate = result.get("indicated_annual")
            if rate is not None and reference_price > 0:
                result["yield"] = rate / reference_price
        return result

    # -- fundamentals --------------------------------------------------------

    def get_fundamentals(self, symbol: str) -> dict[str, Any] | None:
        """Extended per-holding fundamentals for §6.

        ``equity_to_assets`` is derived as ROA/ROE — algebraically exact for
        a shared period (ROA = NI/A, ROE = NI/E ⇒ ROA/ROE = E/A) — which
        avoids a balance-sheet request per holding. Negative or near-zero
        equity makes the ratio meaningless, so a non-positive ROE yields None
        (§6.3).
        """
        key = f"fund4:{symbol}"
        cached = self._cache.get(key, FUNDAMENTALS_TTL)
        if cached is not None:
            return cached.get("data")
        self.call_count += 1
        try:
            info = self._ticker(symbol).info or {}
        except Exception:
            log.debug("fundamentals fetch failed for %s", symbol, exc_info=True)
            return None
        if not info:
            return None
        roe = _num(info.get("returnOnEquity"))
        roa = _num(info.get("returnOnAssets"))
        equity_to_assets = None
        if roe is not None and roa is not None and roe > 0:
            ratio = roa / roe
            if 0 < ratio <= 1.0:  # outside (0,1] means mismatched periods
                equity_to_assets = ratio
        debt_equity = _num(info.get("debtToEquity"))
        data = {
            "symbol": symbol,
            "pe_trailing": _num(info.get("trailingPE")),
            "pe_forward": _num(info.get("forwardPE")),
            "peg": _num(info.get("trailingPegRatio")) or _num(info.get("pegRatio")),
            "pb": _num(info.get("priceToBook")),
            "ps": _num(info.get("priceToSalesTrailing12Months")),
            "ev_ebitda": _num(info.get("enterpriseToEbitda")),
            "gross_margin": _num(info.get("grossMargins")),
            "operating_margin": _num(info.get("operatingMargins")),
            "net_margin": _num(info.get("profitMargins")),
            "roe": roe,
            "roa": roa,
            "equity_to_assets": equity_to_assets,
            "revenue_growth": _num(info.get("revenueGrowth")),
            "eps_growth": _num(info.get("earningsGrowth")),
            "debt_equity": debt_equity / 100.0 if debt_equity is not None else None,
            "current_ratio": _num(info.get("currentRatio")),
            "market_cap": _num(info.get("marketCap")),
            "fcf_yield": _fcf_yield(info),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "as_of": info.get("mostRecentQuarter") or "latest reported",
        }
        self._cache.set(key, {"data": data})
        return data

    # -- fund metadata -------------------------------------------------------

    def get_fund_meta(self, fund: str) -> dict[str, Any] | None:
        """Category / asset class / expense ratio / AUM / sector weights."""
        key = f"fundmeta:{fund}"
        cached = self._cache.get(key, FUND_META_TTL)
        if cached is not None:
            return cached.get("data")
        self.call_count += 1
        data: dict[str, Any] = {"symbol": fund}
        try:
            ticker = self._ticker(fund)
            info = ticker.info or {}
            data.update(
                name=info.get("longName") or info.get("shortName"),
                category=info.get("category"),
                quote_type=info.get("quoteType"),
                aum=_num(info.get("totalAssets")),
                family=info.get("fundFamily"),
                currency=info.get("currency"),
            )
            try:
                funds = ticker.funds_data
                overview = getattr(funds, "fund_overview", None) or {}
                if isinstance(overview, dict):
                    data.setdefault("category", overview.get("categoryName"))
                    data["legal_type"] = overview.get("legalType")
                weights = getattr(funds, "sector_weightings", None)
                if isinstance(weights, dict) and weights:
                    data["sector_weights"] = {
                        str(k): float(v) for k, v in weights.items() if _num(v) is not None
                    }
                classes = getattr(funds, "asset_classes", None)
                if isinstance(classes, dict) and classes:
                    data["asset_classes"] = {
                        str(k): float(v) for k, v in classes.items() if _num(v) is not None
                    }
                data["expense_ratio"] = _expense_ratio(funds)
            except Exception:  # noqa: BLE001 — meta is descriptive, not critical
                log.debug("funds_data unavailable for %s", fund, exc_info=True)
        except Exception:
            log.debug("fund meta fetch failed for %s", fund, exc_info=True)
            return None
        self._cache.set(key, {"data": data})
        return data


def _fcf_yield(info: dict[str, Any]) -> float | None:
    """Free-cash-flow yield = FCF / market cap."""
    fcf = _num(info.get("freeCashflow"))
    cap = _num(info.get("marketCap"))
    if fcf is None or cap is None or cap <= 0:
        return None
    return fcf / cap


def _expense_ratio(funds_data: Any) -> float | None:
    """Annual expense ratio from ``fund_operations`` (fund column, as a fraction)."""
    try:
        frame = funds_data.fund_operations
        if frame is None or getattr(frame, "empty", True):
            return None
        for label in frame.index:
            if "expense ratio" in str(label).lower():
                value = frame.loc[label].iloc[0]
                return _num(value)
    except Exception:  # noqa: BLE001
        log.debug("expense ratio unavailable", exc_info=True)
    return None


def _dividend_growth_streak(dividends: pd.Series) -> int | None:
    """Consecutive calendar years of rising total dividends (excl. this year).

    The current year is excluded because it is incomplete and would compare
    a partial year against a full one.
    """
    try:
        by_year = dividends.groupby(dividends.index.year).sum()
        this_year = dt.date.today().year
        by_year = by_year[by_year.index < this_year]
        if len(by_year) < 2:
            return None
        streak = 0
        values = list(by_year.values)
        for older, newer in zip(reversed(values[:-1]), reversed(values[1:])):
            if newer > older:
                streak += 1
            else:
                break
        return streak
    except Exception:  # noqa: BLE001
        return None
