"""Key-free signals provider backed by yfinance (the default when no FMP key).

Serves the same duck-typed client interface the engine's signal scoring and
screener already consume (``get_analyst_grades`` / ``get_insider_stats`` /
``get_institutional`` / ``get_fundamentals`` / ``get_quote``), so every v3
feature works with **no API key and no new dependency** — yfinance is already
the project's pinned data source.

Field verification (live, 2026-07-20, yfinance 1.2.0):

* ``recommendations`` → DataFrame ``[period, strongBuy, buy, hold, sell,
  strongSell]`` with ``period`` "0m" (current) through "-3m".
* ``insider_purchases`` → 6-month aggregate rows: "Purchases", "Sales",
  "Net Shares Purchased (Sold)" with ``Shares`` and ``Trans`` columns.
* ``institutional_holders`` → ``[Date Reported, Holder, pctHeld, Shares,
  Value, pctChange]`` — per-holder quarter-over-quarter position change.
* ``info`` → trailingPE/forwardPE/trailingPegRatio/grossMargins/
  profitMargins/returnOnEquity/revenueGrowth/debtToEquity/sector/marketCap/
  twoHundredDayAverage.

HONESTY NOTES (v3 §1), carried into the UI via :data:`SOURCE_NOTES`:

* Institutional direction is measured across the **top ~10 institutional
  holders Yahoo discloses**, not the full 13F universe: the sub-score is the
  net count of holders increasing vs decreasing (sign-based, so a "new
  position" row reported as +100% cannot dominate a mean). The basis and the
  as-of quarter are surfaced in the breakdown.
* Insider volumes are **share counts** (Yahoo's aggregate), not USD.
* There are no TipRanks-partnership fields here — none are fabricated.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import yfinance as yf

from ..cache import QUOTE_TTL, CacheLike, NullCache

log = logging.getLogger(__name__)

#: Per-capability cache TTLs (seconds), mirroring the FMP client's.
DEFAULT_TTLS: dict[str, float] = {
    "grades": 6 * 3600.0,
    "insider": 12 * 3600.0,
    "institutional": 24 * 3600.0,
    "fundamentals": 24 * 3600.0,
    "quote": QUOTE_TTL,
}

SOURCE_NOTES = {
    "analyst": "Yahoo Finance analyst recommendation counts (current period).",
    "insider": (
        "Yahoo Finance 6-month insider aggregate (share counts, from SEC "
        "Form 4 filings — lagged by filing dates)."
    ),
    "institutional": (
        "Yahoo Finance top institutional holders — net count increasing vs "
        "decreasing among the ~10 largest holders, quarterly and lagged "
        "~45 days. Not the full 13F universe."
    ),
    "fundamentals": "Yahoo Finance key statistics (trailing where available).",
    "momentum": "Yahoo Finance price vs its 200-day average.",
}


def _num(value: Any) -> float | None:
    """Coerce to a finite float, else None (bools and NaN rejected)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _rows(frame: Any) -> list[dict[str, Any]]:
    """DataFrame → list of dicts; anything unusable → []."""
    if frame is None:
        return []
    try:
        if getattr(frame, "empty", True):
            return []
        return frame.reset_index().to_dict("records")
    except Exception:  # noqa: BLE001 — never let a shape surprise abort a run
        log.debug("unexpected frame shape", exc_info=True)
        return []


def _institutions_percent(ticker: Any) -> float | None:
    """Institutional ownership % from ``major_holders``.

    The label lives in the frame's index, which yfinance leaves unnamed — so
    ``reset_index()`` yields it under "index" (not "Breakdown", which is only
    a display header). Scan every cell for the label rather than guessing the
    column name, so either shape works.
    """
    try:
        for row in _rows(ticker.major_holders):
            if any(
                str(value).strip() == "institutionsPercentHeld"
                for value in row.values()
            ):
                fraction = _num(row.get("Value"))
                return fraction * 100.0 if fraction is not None else None
    except Exception:  # noqa: BLE001 — ownership level is a nice-to-have
        log.debug("major_holders unavailable", exc_info=True)
    return None


class YahooSignalsProvider:
    """Signals client backed by yfinance — free, no key, unmetered."""

    #: The engine's cost governor skips budget gating for unmetered sources
    #: (Yahoo has no credit system; politeness is handled by the bounded pool).
    metered = False
    source_name = "Yahoo Finance (free, no API key)"

    def __init__(
        self,
        cache: CacheLike | None = None,
        ttls: dict[str, float] | None = None,
        ticker_factory: Any = None,
    ) -> None:
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._ttls = dict(DEFAULT_TTLS)
        if ttls:
            self._ttls.update(ttls)
        self._ticker = ticker_factory if ticker_factory is not None else yf.Ticker
        self.call_count = 0

    def available(self) -> bool:
        """Always available — no credentials required."""
        return True

    def is_plan_gated(self, endpoint: str) -> bool:
        """No plan tiers exist for this source."""
        return False

    # -- shared cached accessor ---------------------------------------------

    def _cached(self, capability: str, symbol: str, fetch) -> Any:
        key = f"yfsig:{capability}:{symbol}"
        cached = self._cache.get(key, self._ttls.get(capability, QUOTE_TTL))
        if cached is not None:
            return cached.get("data")
        self.call_count += 1
        try:
            data = fetch(self._ticker(symbol))
        except Exception:
            log.debug("yahoo signals %s failed for %s", capability, symbol, exc_info=True)
            return None
        if data is not None:  # never cache failures
            self._cache.set(key, {"data": data})
        return data

    # -- capabilities --------------------------------------------------------

    def get_analyst_grades(self, symbol: str) -> dict[str, Any] | None:
        """Current-period buy/hold/sell counts from ``recommendations``."""
        def fetch(ticker: Any) -> dict[str, Any] | None:
            rows = _rows(ticker.recommendations)
            if not rows:
                return None
            current = next(
                (r for r in rows if str(r.get("period")).strip() == "0m"), rows[0]
            )
            counts = {
                "strong_buy": int(_num(current.get("strongBuy")) or 0),
                "buy": int(_num(current.get("buy")) or 0),
                "hold": int(_num(current.get("hold")) or 0),
                "sell": int(_num(current.get("sell")) or 0),
                "strong_sell": int(_num(current.get("strongSell")) or 0),
            }
            if not any(counts.values()):
                return None
            counts.update(
                symbol=symbol,
                period=str(current.get("period", "0m")),
                source=SOURCE_NOTES["analyst"],
            )
            return counts

        return self._cached("grades", symbol, fetch)

    def get_insider_stats(self, symbol: str, months: int = 6) -> dict[str, Any] | None:
        """6-month insider aggregate from ``insider_purchases`` (share counts).

        ``months`` is accepted for interface parity but Yahoo publishes a
        fixed 6-month window — the actual window is reported back so the UI
        never implies a period we didn't measure.
        """
        def fetch(ticker: Any) -> dict[str, Any] | None:
            rows = _rows(ticker.insider_purchases)
            if not rows:
                return None
            label_col = next(
                (c for c in rows[0] if "Insider Purchases" in str(c)), None
            )
            if label_col is None:
                return None
            buys = sells = None
            buy_trans = sell_trans = 0
            for row in rows:
                label = str(row.get(label_col, "")).strip().lower()
                shares = _num(row.get("Shares"))
                trans = _num(row.get("Trans"))
                if label == "purchases":
                    buys, buy_trans = shares, int(trans or 0)
                elif label == "sales":
                    sells, sell_trans = shares, int(trans or 0)
            if buys is None and sells is None:
                return None
            return {
                "symbol": symbol,
                "buy_count": buy_trans,
                "sell_count": sell_trans,
                "buy_volume": buys or 0.0,   # SHARES (not USD) — labeled below
                "sell_volume": sells or 0.0,
                "volume_unit": "shares",
                "window_months": 6,  # Yahoo's fixed window, reported honestly
                "as_of": None,
                "source": SOURCE_NOTES["insider"],
            }

        return self._cached("insider", symbol, fetch)

    def get_institutional(self, symbol: str) -> dict[str, Any] | None:
        """Top-holder QoQ direction + ownership level.

        Returns ``investors``/``investors_prev`` synthesized so the existing
        :func:`fund_analyzer.core.institutional_subscore` formula
        ``(investors − prev)/prev`` reproduces the net-direction ratio
        exactly: with ``n`` disclosed holders, ``prev = n`` and
        ``investors = n + (increasing − decreasing)``. The raw counts and the
        basis string travel alongside so the breakdown stays hand-checkable.
        """
        def fetch(ticker: Any) -> dict[str, Any] | None:
            rows = _rows(ticker.institutional_holders)
            if not rows:
                return None
            changes = [_num(r.get("pctChange")) for r in rows]
            changes = [c for c in changes if c is not None]
            if not changes:
                return None
            increasing = sum(1 for c in changes if c > 0)
            decreasing = sum(1 for c in changes if c < 0)
            n = len(changes)
            as_of = None
            first_date = rows[0].get("Date Reported")
            if first_date is not None:
                as_of = str(first_date)[:10]
            ownership = _institutions_percent(ticker)
            return {
                "symbol": symbol,
                # Synthesized so the shared sub-score formula yields
                # (increasing − decreasing) / n exactly:
                "investors": n + (increasing - decreasing),
                "investors_prev": n,
                "holders_increasing": increasing,
                "holders_decreasing": decreasing,
                "holders_disclosed": n,
                "ownership_pct": ownership,
                "as_of": as_of,
                "basis": "top disclosed holders (not full 13F)",
                "source": SOURCE_NOTES["institutional"],
            }

        return self._cached("institutional", symbol, fetch)

    def get_fundamentals(self, symbol: str) -> dict[str, Any] | None:
        """Key ratios + sector from ``info`` (same keys the FMP client emits)."""
        def fetch(ticker: Any) -> dict[str, Any] | None:
            info = ticker.info or {}
            if not info:
                return None
            debt_equity = _num(info.get("debtToEquity"))
            if debt_equity is not None:
                debt_equity /= 100.0  # Yahoo reports percent; FMP reports ratio
            sector = info.get("sector")
            result = {
                "symbol": symbol,
                "pe": _num(info.get("trailingPE")) or _num(info.get("forwardPE")),
                "peg": _num(info.get("trailingPegRatio")) or _num(info.get("pegRatio")),
                "gross_margin": _num(info.get("grossMargins")),
                "net_margin": _num(info.get("profitMargins")),
                "debt_equity": debt_equity,
                "roe": _num(info.get("returnOnEquity")),
                "revenue_growth": _num(info.get("revenueGrowth")),
                "sector": sector if isinstance(sector, str) and sector else None,
                "as_of": None,
                "source": SOURCE_NOTES["fundamentals"],
            }
            return result if any(
                result[k] is not None
                for k in ("pe", "peg", "gross_margin", "net_margin", "roe", "revenue_growth")
            ) else None

        return self._cached("fundamentals", symbol, fetch)

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        """Price, 200-day average (momentum), market cap, consensus target."""
        def fetch(ticker: Any) -> dict[str, Any] | None:
            info = ticker.info or {}
            if not info:
                return None
            price = _num(info.get("currentPrice")) or _num(info.get("regularMarketPrice"))
            return {
                "symbol": symbol,
                "price": price,
                "price_avg_200": _num(info.get("twoHundredDayAverage")),
                "market_cap": _num(info.get("marketCap")),
                "target_median": _num(info.get("targetMedianPrice")),
                "target_mean": _num(info.get("targetMeanPrice")),
                "target_high": _num(info.get("targetHighPrice")),
                "target_low": _num(info.get("targetLowPrice")),
                "source": SOURCE_NOTES["momentum"],
            }

        return self._cached("quote", symbol, fetch)

    def screen(self, criteria: dict[str, Any]) -> list[dict[str, Any]]:
        """No market-wide screener exists here — the cross-fund universe
        (the point of §5) is built from holdings, not from this call."""
        return []
