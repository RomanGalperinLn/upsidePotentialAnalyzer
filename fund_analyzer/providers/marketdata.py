"""Market-data provider for the research report: price history and fund meta.

Lives beside :mod:`fund_analyzer.providers.yahoo` (which owns quotes and
holdings) rather than inside it: the report needs a distinct set of
capabilities and keeping them separate keeps each module readable. Same rules
apply — this is the only place these network calls happen, everything is
cached, and nothing here computes analytics (that is
:mod:`fund_analyzer.analytics`, which is pure).

(v4.1 scope reduction: the dividend and per-holding fundamental capabilities
were removed along with those report sections, so this module now serves only
price history — total return plus raw close — and fund metadata for benchmark
selection and sector allocation.)

Live-behavior note (verified 2026-07-20, yfinance 1.2.0):
``history(auto_adjust=False)`` returns BOTH raw ``Close`` and dividend/split-
adjusted ``Adj Close``. The report uses ``Adj Close`` as the total-return
series and keeps ``Close`` for price-return display.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable

import pandas as pd
import yfinance as yf

from ..cache import CacheLike, NullCache

log = logging.getLogger(__name__)

#: Cache TTLs (seconds): daily-grain data is cached for a day.
HISTORY_TTL = 24 * 3600.0
FUND_META_TTL = 24 * 3600.0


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
            # Company identity fields (sector/industry/exchange/description/…).
            # These already live in the ``assetProfile`` module of the .info call
            # above — extracting them costs nothing extra and lets the stock
            # report render a real identity when no FMP profile is configured
            # (without them the header fell back to the bare ticker). None for a
            # fund/ETF, which simply has no such fields.
            data.update(
                sector=info.get("sector"),
                industry=info.get("industry"),
                exchange=info.get("fullExchangeName") or info.get("exchange"),
                country=info.get("country"),
                website=info.get("website"),
                description=info.get("longBusinessSummary"),
                market_cap=_num(info.get("marketCap")),
                beta=_num(info.get("beta")),
                avg_volume=_num(info.get("averageVolume")),
                shares_outstanding=_num(info.get("sharesOutstanding")),
            )
            try:
                funds = ticker.funds_data
                overview = getattr(funds, "fund_overview", None) or {}
                if isinstance(overview, dict):
                    # NOT setdefault: "category" was already set (possibly to
                    # None) from .info above, and setdefault never replaces an
                    # existing None — which silently killed this fallback and
                    # with it the resolver's whole category layer (audit F-2).
                    if not data.get("category"):
                        data["category"] = overview.get("categoryName")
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
                # Reported annual turnover ratio (Tier 1): fund_operations row,
                # falling back to the .info field. yfinance's CONVENTION for this
                # field is a FRACTION (0.25 = 25%); it is occasionally delivered
                # already as a percent (48.97) — the units bug — which is
                # recovered + plausibility-checked in turnover.interpret_reported_
                # turnover, NOT here (the config threshold lives in that layer).
                # The value is passed through raw so that layer sees the source
                # magnitude. None (never 0) when the fund does not disclose it.
                data["turnover_ratio"] = _operations_row(funds, "turnover")
            except Exception:  # noqa: BLE001 — meta is descriptive, not critical
                log.debug("funds_data unavailable for %s", fund, exc_info=True)
            if data.get("turnover_ratio") is None:
                data["turnover_ratio"] = _num(info.get("annualHoldingsTurnover"))
            # Fiscal as-of for the reported turnover (§4): it is an annual,
            # fiscal-year figure. yfinance discloses the fiscal-year-end only via
            # .info['lastFiscalYearEnd'] (a UTC epoch), and not for every fund —
            # left None when absent (the renderer says so; never fabricated).
            data["turnover_as_of"] = _epoch_to_date(info.get("lastFiscalYearEnd"))
        except Exception:
            log.debug("fund meta fetch failed for %s", fund, exc_info=True)
            return None
        self._cache.set(key, {"data": data})
        return data


def _expense_ratio(funds_data: Any) -> float | None:
    """Annual expense ratio from ``fund_operations`` (fund column, as a fraction)."""
    return _operations_row(funds_data, "expense ratio")


def _epoch_to_date(value: Any) -> str | None:
    """A UTC epoch seconds value → ``YYYY-MM-DD``, or None."""
    n = _num(value)
    if n is None or n <= 0:
        return None
    try:
        import datetime as _dt

        return _dt.datetime.fromtimestamp(n, _dt.timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):  # pragma: no cover
        return None


def _operations_row(funds_data: Any, needle: str) -> float | None:
    """First ``fund_operations`` row whose label contains ``needle`` (case-
    insensitive), fund column, as a number. None when absent — never 0."""
    try:
        frame = funds_data.fund_operations
        if frame is None or getattr(frame, "empty", True):
            return None
        for label in frame.index:
            if needle in str(label).lower():
                return _num(frame.loc[label].iloc[0])
    except Exception:  # noqa: BLE001
        log.debug("fund_operations row %r unavailable", needle, exc_info=True)
    return None
