"""CIO-class visual analytics data — bubble map + quality/risk matrix (pure).

Both are built entirely from data the engine already fetches (holdings, weights,
price histories, the v3 composite) and are strictly **descriptive**: axes and
quadrants are labeled by their metrics, never by verdicts. Every plotted value is
traceable to shown inputs — the transparency the institutional originals lack.

Pure: price/return series and composite scores are fetched by the provider layer
and passed in; this module only computes and arranges the coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from . import analytics as an

PERIODS_PER_YEAR = {"daily": 252.0, "weekly": 52.0, "monthly": 12.0}

# Descriptive subtitle/label templates (banned-phrase-clean).
BUBBLE_CAVEAT_RETURN = ("Realized volatility and total return over the window shown — "
                        "past performance, not a forecast.")
BUBBLE_CAVEAT_UPSIDE = ("Realized volatility (past) against analyst consensus upside "
                        "(forward, third-party opinion) — not a prediction.")


# ===========================================================================
#  Risk / return / correlation bubble map (§1)
# ===========================================================================


@dataclass
class BubblePoint:
    symbol: str
    name: str | None
    sector: str | None
    weight: float
    volatility: float | None          # annualized
    y_value: float | None             # window return OR analyst upside (per axis)
    correlation: float | None         # to the fund
    observations: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"symbol": self.symbol, "name": self.name, "sector": self.sector,
                "weight": self.weight, "volatility": self.volatility, "y_value": self.y_value,
                "correlation": self.correlation, "observations": self.observations}


@dataclass
class BubbleMap:
    points: list[BubblePoint]
    tail_weight: float                # aggregated grey "other" bubble weight
    tail_count: int
    window: str
    frequency: str
    y_axis: str                       # "return" | "upside"
    analyzed_weight: float
    excluded: list[dict[str, Any]] = field(default_factory=list)
    fund_point: dict[str, Any] | None = None
    benchmark_point: dict[str, Any] | None = None
    caveats: list[str] = field(default_factory=list)

    @property
    def subtitle(self) -> str:
        cov = f"{self.analyzed_weight * 100:.0f}% of fund weight"
        return (f"holdings by realized volatility and "
                f"{'return' if self.y_axis == 'return' else 'analyst upside'}, "
                f"{self.window} · {self.frequency} · {cov}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "points": [p.to_dict() for p in self.points],
            "tail_weight": self.tail_weight, "tail_count": self.tail_count,
            "window": self.window, "frequency": self.frequency, "y_axis": self.y_axis,
            "analyzed_weight": self.analyzed_weight, "excluded": self.excluded,
            "fund_point": self.fund_point, "benchmark_point": self.benchmark_point,
            "subtitle": self.subtitle,
            "caveat": BUBBLE_CAVEAT_RETURN if self.y_axis == "return" else BUBBLE_CAVEAT_UPSIDE,
            "caveats": self.caveats,
        }


def _window_return(prices: pd.Series | None, window: str) -> float | None:
    return an.period_return(prices, window) if prices is not None else None


def _returns(prices: pd.Series | None, window: str, freq: str) -> pd.Series | None:
    if prices is None:
        return None
    r = an.to_returns(an.window_slice(prices, window), freq)
    return r if len(r) >= 2 else None


def _point_from_prices(prices, window, freq):
    r = _returns(prices, window, freq)
    if r is None:
        return None
    return {"volatility": an.annualized_volatility(r, freq),
            "y_value": _window_return(prices, window)}


def compute_bubble_map(
    holdings: Sequence[Mapping[str, Any]],
    prices_by_symbol: Mapping[str, pd.Series],
    fund_prices: pd.Series | None,
    *,
    window: str = "1Y",
    frequency: str = "weekly",
    min_obs: int = 20,
    top_n: int = 30,
    y_axis: str = "return",
    benchmark_symbol: str | None = None,
    benchmark_prices: pd.Series | None = None,
) -> BubbleMap:
    """Build the bubble map (§1): x=vol, y=window return or upside, size=weight,
    colour=correlation to the fund. Top-N by weight are plotted; the tail is one
    grey "other" bubble; short-history holdings are excluded and disclosed."""
    freq = frequency if frequency in PERIODS_PER_YEAR else "weekly"
    fund_returns = _returns(fund_prices, window, freq)

    equities = [h for h in holdings
                if h.get("symbol") and "non-equity" not in (h.get("flags") or []) and (h.get("weight") or 0) > 0]
    equities = sorted(equities, key=lambda h: -(h.get("weight") or 0.0))

    points: list[BubblePoint] = []
    excluded: list[dict[str, Any]] = []
    for h in equities:
        sym = h["symbol"]
        prices = prices_by_symbol.get(sym)
        r = _returns(prices, window, freq)
        if r is None or len(r) < min_obs:
            excluded.append({"symbol": sym, "weight": float(h.get("weight") or 0.0),
                             "reason": "insufficient window history"})
            continue
        corr = None
        if fund_returns is not None:
            aligned = an.align(r, fund_returns)
            if len(aligned[0]) >= min_obs and np.std(aligned[0]) > 0 and np.std(aligned[1]) > 0:
                corr = float(np.corrcoef(aligned[0].to_numpy(), aligned[1].to_numpy())[0][1])
        y = h.get("upside") if y_axis == "upside" else _window_return(prices, window)
        points.append(BubblePoint(
            symbol=sym, name=h.get("name"), sector=h.get("sector"),
            weight=float(h.get("weight") or 0.0), volatility=an.annualized_volatility(r, freq),
            y_value=y, correlation=corr, observations=len(r)))

    # top-N plotted; the rest aggregate into one grey "other" bubble (§1.3)
    plotted = points[:top_n]
    tail = points[top_n:]
    tail_weight = sum(p.weight for p in tail)
    analyzed_weight = sum(p.weight for p in points)

    caveats: list[str] = []
    if excluded:
        caveats.append(f"{len(excluded)} holding(s) excluded for insufficient window history: "
                       f"{', '.join(e['symbol'] for e in excluded[:6])}.")
    if tail:
        caveats.append(f"Tail of {len(tail)} smaller holdings aggregated into one bubble "
                       f"({tail_weight * 100:.0f}% of fund).")

    fund_point = _point_from_prices(fund_prices, window, freq) if y_axis == "return" else None
    bench_point = None
    if benchmark_prices is not None and y_axis == "return":
        bp = _point_from_prices(benchmark_prices, window, freq)
        if bp:
            bench_point = {**bp, "symbol": benchmark_symbol}
    if fund_point is not None:
        fund_point = {**fund_point, "symbol": "FUND"}

    return BubbleMap(
        points=plotted, tail_weight=tail_weight, tail_count=len(tail), window=window,
        frequency=freq, y_axis=y_axis, analyzed_weight=analyzed_weight, excluded=excluded,
        fund_point=fund_point, benchmark_point=bench_point, caveats=caveats)


# ===========================================================================
#  Quality / risk matrix — transparent version (§2)
# ===========================================================================

MATRIX_CAVEAT = (
    "The composite is a relative, lagged screen (its inputs are shown and it is "
    "reconstructable); volatility/beta are historical. Coordinates, not verdicts."
)
#: Quadrant labels are METRIC-ONLY (§2.3) — never "attractive"/"avoid"/etc.
_QUADRANT_LABELS = {
    "vol": {"tl": "higher composite · lower volatility", "tr": "higher composite · higher volatility",
            "bl": "lower composite · lower volatility", "br": "lower composite · higher volatility"},
    "beta": {"tl": "higher composite · lower beta", "tr": "higher composite · higher beta",
             "bl": "lower composite · lower beta", "br": "lower composite · higher beta"},
}


@dataclass
class MatrixPoint:
    symbol: str
    name: str | None
    weight: float
    risk: float | None                 # volatility or beta
    composite_percentile: float | None
    y_source: str                      # "composite" | "fundamentals"

    def to_dict(self) -> dict[str, Any]:
        return {"symbol": self.symbol, "name": self.name, "weight": self.weight,
                "risk": self.risk, "composite_percentile": self.composite_percentile,
                "y_source": self.y_source}


@dataclass
class QualityMatrix:
    available: bool
    reason: str | None
    points: list[MatrixPoint]
    risk_axis: str                     # "vol" | "beta"
    y_source: str                      # "composite" | "fundamentals"
    risk_median: float | None
    composite_median: float | None
    quadrant_labels: dict[str, str]
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available, "reason": self.reason,
            "points": [p.to_dict() for p in self.points], "risk_axis": self.risk_axis,
            "y_source": self.y_source, "risk_median": self.risk_median,
            "composite_median": self.composite_median, "quadrant_labels": self.quadrant_labels,
            "caveat": MATRIX_CAVEAT, "caveats": self.caveats,
        }


def compute_quality_matrix(
    holdings: Sequence[Mapping[str, Any]],
    composite_by_symbol: Mapping[str, float] | None,
    risk_by_symbol: Mapping[str, float],
    *,
    risk_axis: str = "vol",
    signals_available: bool = True,
    fundamentals_by_symbol: Mapping[str, float] | None = None,
) -> QualityMatrix:
    """Quality/risk matrix (§2): x=risk (vol|beta), y=the v3 composite percentile.

    The composite percentiles are used VERBATIM (§6.2 consistency). Degradation
    ladder (§2.2): no signals → the fundamentals sub-score percentile if
    available, else hidden with a "requires signals (FMP)" note — never a fake
    score. Quadrant gridlines are the medians of the plotted set.
    """
    axis = risk_axis if risk_axis in ("vol", "beta") else "vol"
    labels = _QUADRANT_LABELS[axis]
    caveats: list[str] = []

    if signals_available and composite_by_symbol:
        y_source, y_map = "composite", composite_by_symbol
    elif fundamentals_by_symbol:
        y_source, y_map = "fundamentals", fundamentals_by_symbol
        caveats.append("Composite unavailable (no signals) — showing the fundamentals "
                       "sub-score percentile instead.")
    else:
        return QualityMatrix(
            available=False, reason="requires signals (FMP) — no composite score available",
            points=[], risk_axis=axis, y_source="none", risk_median=None,
            composite_median=None, quadrant_labels=labels,
            caveats=["Quality/risk matrix requires the v3 composite (FMP signals); "
                     "not shown because no score is available."])

    points: list[MatrixPoint] = []
    for h in holdings:
        sym = h.get("symbol")
        if not sym or "non-equity" in (h.get("flags") or []) or (h.get("weight") or 0) <= 0:
            continue
        pct = y_map.get(sym)
        if pct is None:
            continue
        points.append(MatrixPoint(symbol=sym, name=h.get("name"), weight=float(h.get("weight") or 0.0),
                                  risk=risk_by_symbol.get(sym), composite_percentile=float(pct),
                                  y_source=y_source))
    risks = [p.risk for p in points if p.risk is not None]
    comps = [p.composite_percentile for p in points if p.composite_percentile is not None]
    risk_median = float(np.median(risks)) if risks else None
    composite_median = float(np.median(comps)) if comps else None
    return QualityMatrix(
        available=bool(points), reason=None if points else "no scored holdings to plot",
        points=points, risk_axis=axis, y_source=y_source, risk_median=risk_median,
        composite_median=composite_median, quadrant_labels=labels, caveats=caveats)
