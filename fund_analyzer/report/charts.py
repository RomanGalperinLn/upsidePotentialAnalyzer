"""Chart rendering for the research report (§11).

Every chart returns a base64-encoded PNG string, ready to embed as a
``data:`` URI — the report makes zero external requests.

Design rules enforced here:

* **Print-friendly.** White background, dark ink: the report is printed to
  PDF, and the GUI's dark theme would burn toner and read badly on paper.
* **Self-labeling.** Each chart carries its own title, axis labels, legend,
  data source and window, because a reader skimming a PDF may see one chart
  in isolation.
* **Consistent identity.** A series keeps the same colour in every chart
  (:func:`series_color`), so "the blue line" means the same fund throughout.
* **Never a broken image.** Missing or too-short data renders a labeled
  placeholder rather than raising or emitting an empty axes.
* **Deterministic.** No randomness, and PNG metadata is stripped so two
  builds on identical data are byte-identical (§14.6).
"""

from __future__ import annotations

import base64
import io
import logging
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from .. import analytics as an

log = logging.getLogger(__name__)

DEFAULT_DPI = 150

# Print palette: dark ink on white. The fund is always the first colour.
FUND_COLOR = "#1f4e79"
BENCH_COLORS = ("#c1121f", "#2a9d8f", "#e09f3e", "#6a4c93")
POSITIVE = "#2a7f45"
NEGATIVE = "#b3261e"
NEUTRAL = "#5a6472"
GRID = "#d8dce2"
INK = "#1c1e21"

_PALETTE_CACHE: dict[str, str] = {}


def series_color(name: str, fund: str | None = None) -> str:
    """Stable colour for a named series across every chart in the report."""
    if fund is not None and name == fund:
        return FUND_COLOR
    if name not in _PALETTE_CACHE:
        _PALETTE_CACHE[name] = BENCH_COLORS[len(_PALETTE_CACHE) % len(BENCH_COLORS)]
    return _PALETTE_CACHE[name]


def reset_palette() -> None:
    """Clear cached colours (keeps successive builds deterministic)."""
    _PALETTE_CACHE.clear()


# --- plumbing ----------------------------------------------------------------


def _new_figure(width: float = 9.0, height: float = 4.4) -> tuple[Figure, Any]:
    figure = Figure(figsize=(width, height), facecolor="white")
    axes = figure.add_subplot(111)
    axes.set_facecolor("white")
    for spine in ("top", "right"):
        axes.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        axes.spines[spine].set_color(GRID)
    axes.tick_params(colors=INK, labelsize=8)
    axes.grid(True, color=GRID, linewidth=0.6, alpha=0.8)
    axes.set_axisbelow(True)
    return figure, axes


def _finish(figure: Figure, axes: Any, title: str, source: str, dpi: int) -> str:
    axes.set_title(title, color=INK, fontsize=11, loc="left", pad=10)
    figure.text(
        0.005, 0.005, source, fontsize=6.5, color=NEUTRAL,
        ha="left", va="bottom",
    )
    figure.tight_layout(rect=(0, 0.03, 1, 1))
    return _to_base64(figure, dpi)


def _to_base64(figure: Figure, dpi: int = DEFAULT_DPI) -> str:
    """Render once to PNG and base64-encode, stripping non-deterministic metadata."""
    buffer = io.BytesIO()
    FigureCanvasAgg(figure)
    # metadata Software=None: matplotlib otherwise stamps its version into the
    # PNG, which would make byte-comparison across builds fail (§14.6).
    figure.savefig(
        buffer, format="png", dpi=dpi, facecolor="white",
        bbox_inches="tight", metadata={"Software": None},
    )
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def placeholder(title: str, message: str, dpi: int = DEFAULT_DPI) -> str:
    """A labeled 'no data' panel — never a broken or empty image."""
    figure, axes = _new_figure(height=2.6)
    axes.grid(False)
    axes.set_xticks([])
    axes.set_yticks([])
    axes.text(
        0.5, 0.5, message, ha="center", va="center",
        color=NEUTRAL, fontsize=10, transform=axes.transAxes, wrap=True,
    )
    return _finish(figure, axes, title, "", dpi)


def _guard(title: str, condition: bool, message: str, dpi: int):
    """Return a placeholder when ``condition`` fails, else None."""
    return None if condition else placeholder(title, message, dpi)


# --- 1. rebased performance ---------------------------------------------------


def chart_rebased_performance(
    fund: str,
    fund_prices: pd.Series,
    benchmark_prices: Mapping[str, pd.Series],
    window: str = "1Y",
    dpi: int = DEFAULT_DPI,
) -> str:
    """Fund vs benchmarks, total-return, rebased to 100 at window start (§4.2)."""
    title = f"Total-return performance, rebased to 100 — {window}"
    source = (
        "Source: Yahoo Finance adjusted close (dividends reinvested). "
        f"Window: {window}. Past performance does not indicate future results."
    )
    fund_window = an.window_slice(fund_prices, window)
    if (bad := _guard(title, len(fund_window) >= 2, "Insufficient price history for this window.", dpi)):
        return bad
    figure, axes = _new_figure()
    series_list = [(fund, fund_window)] + [
        (name, an.window_slice(prices, window)) for name, prices in benchmark_prices.items()
    ]
    # Align everything to the fund's dates so lines share a common start.
    for name, prices in series_list:
        if len(prices) < 2:
            continue
        aligned_fund, aligned = an.align(fund_window, prices)
        drawn = an.rebase(aligned if name != fund else aligned_fund)
        axes.plot(
            drawn.index, drawn.values, label=name,
            color=series_color(name, fund), linewidth=1.8 if name == fund else 1.2,
        )
    axes.axhline(100, color=NEUTRAL, linewidth=0.7, linestyle=":")
    axes.set_ylabel("Growth of 100", color=INK, fontsize=9)
    axes.set_xlabel("Date", color=INK, fontsize=9)
    axes.legend(frameon=False, fontsize=8, loc="best")
    return _finish(figure, axes, title, source, dpi)


# --- 2. cumulative excess return ---------------------------------------------


def chart_excess_return(
    fund: str,
    fund_prices: pd.Series,
    benchmark: str,
    benchmark_prices: pd.Series,
    window: str = "1Y",
    dpi: int = DEFAULT_DPI,
) -> str:
    """Cumulative outperformance of the fund over its primary benchmark."""
    title = f"Cumulative return difference: {fund} minus {benchmark} — {window}"
    source = (
        "Source: Yahoo Finance adjusted close. Difference of rebased total-return "
        f"indices over {window}. Descriptive of the past only."
    )
    fund_window = an.window_slice(fund_prices, window)
    bench_window = an.window_slice(benchmark_prices, window)
    aligned_fund, aligned_bench = an.align(fund_window, bench_window)
    if (bad := _guard(title, len(aligned_fund) >= 2, "Insufficient overlapping history.", dpi)):
        return bad
    difference = an.rebase(aligned_fund) - an.rebase(aligned_bench)
    figure, axes = _new_figure(height=3.4)
    axes.plot(difference.index, difference.values, color=FUND_COLOR, linewidth=1.6)
    axes.fill_between(
        difference.index, 0, difference.values,
        where=(difference.values >= 0), color=POSITIVE, alpha=0.18, interpolate=True,
    )
    axes.fill_between(
        difference.index, 0, difference.values,
        where=(difference.values < 0), color=NEGATIVE, alpha=0.18, interpolate=True,
    )
    axes.axhline(0, color=NEUTRAL, linewidth=0.8)
    axes.set_ylabel("Index points vs benchmark", color=INK, fontsize=9)
    axes.set_xlabel("Date", color=INK, fontsize=9)
    return _finish(figure, axes, title, source, dpi)


# --- 3. drawdown --------------------------------------------------------------


def chart_drawdown(
    fund: str,
    fund_prices: pd.Series,
    benchmark: str | None = None,
    benchmark_prices: pd.Series | None = None,
    window: str = "1Y",
    dpi: int = DEFAULT_DPI,
) -> str:
    """Underwater plot: decline from each series' own running peak."""
    title = f"Drawdown from running peak — {window}"
    source = (
        "Source: Yahoo Finance adjusted close. Drawdown = price / running peak − 1. "
        f"Window: {window}."
    )
    fund_window = an.window_slice(fund_prices, window)
    if (bad := _guard(title, len(fund_window) >= 2, "Insufficient price history.", dpi)):
        return bad
    figure, axes = _new_figure(height=3.4)

    def underwater(prices: pd.Series) -> pd.Series:
        return prices / prices.cummax() - 1.0

    fund_dd = underwater(fund_window)
    axes.plot(fund_dd.index, fund_dd.values * 100, color=FUND_COLOR, linewidth=1.5, label=fund)
    axes.fill_between(fund_dd.index, 0, fund_dd.values * 100, color=FUND_COLOR, alpha=0.15)
    if benchmark and benchmark_prices is not None:
        bench_window = an.window_slice(benchmark_prices, window)
        if len(bench_window) >= 2:
            bench_dd = underwater(bench_window)
            axes.plot(
                bench_dd.index, bench_dd.values * 100,
                color=series_color(benchmark, fund), linewidth=1.1,
                linestyle="--", label=benchmark,
            )
    axes.set_ylabel("Drawdown (%)", color=INK, fontsize=9)
    axes.set_xlabel("Date", color=INK, fontsize=9)
    axes.legend(frameon=False, fontsize=8, loc="lower left")
    return _finish(figure, axes, title, source, dpi)


# --- 4. beta scatter ----------------------------------------------------------


def chart_beta_scatter(
    fund: str,
    fund_returns: pd.Series,
    benchmark: str,
    benchmark_returns: pd.Series,
    regression: an.Regression,
    dpi: int = DEFAULT_DPI,
) -> str:
    """Periodic-return scatter with the fitted OLS line, beta and R² annotated."""
    title = f"{fund} vs {benchmark} periodic returns with fitted line"
    source = (
        f"Source: Yahoo Finance adjusted close. {regression.frequency.title()} returns, "
        f"{regression.observations} observations. Regression is descriptive, not predictive."
    )
    asset, bench = an.align(fund_returns, benchmark_returns)
    if (bad := _guard(title, len(asset) >= an.MIN_OBSERVATIONS and regression.beta is not None,
                      "Insufficient overlapping history to fit a regression.", dpi)):
        return bad
    figure, axes = _new_figure(width=6.4, height=4.4)
    axes.scatter(bench.values * 100, asset.values * 100, s=16, color=FUND_COLOR, alpha=0.65)
    x_line = np.linspace(float(bench.min()), float(bench.max()), 50)
    intercept = float(asset.mean() - regression.beta * bench.mean())
    axes.plot(
        x_line * 100, (intercept + regression.beta * x_line) * 100,
        color=NEGATIVE, linewidth=1.4,
    )
    axes.axhline(0, color=NEUTRAL, linewidth=0.6)
    axes.axvline(0, color=NEUTRAL, linewidth=0.6)
    annotation = f"β = {regression.beta:.2f}\nR² = {regression.r_squared:.2f}"
    if regression.r_squared is not None and regression.r_squared < 0.5:
        annotation += "\n(low R²: benchmark\nexplains little)"
    axes.text(
        0.03, 0.97, annotation, transform=axes.transAxes, va="top", ha="left",
        fontsize=9, color=INK,
        bbox={"facecolor": "white", "edgecolor": GRID, "boxstyle": "round,pad=0.4"},
    )
    axes.set_xlabel(f"{benchmark} return (%)", color=INK, fontsize=9)
    axes.set_ylabel(f"{fund} return (%)", color=INK, fontsize=9)
    return _finish(figure, axes, title, source, dpi)


# --- 5. per-holding upside with dispersion -----------------------------------


def chart_holding_upside(
    rows: Sequence[Mapping[str, Any]],
    limit: int = 20,
    dpi: int = DEFAULT_DPI,
) -> str:
    """Analyst-implied upside per holding with low/high dispersion whiskers."""
    title = "Analyst-target implied move by holding (third-party opinion)"
    source = (
        "Source: consensus price targets via Yahoo Finance / FMP. Whiskers span the "
        "low-to-high analyst target. Targets are opinions, not guarantees."
    )
    usable = [r for r in rows if r.get("upside") is not None][:limit]
    if (bad := _guard(title, bool(usable), "No holdings had usable analyst targets.", dpi)):
        return bad
    usable = list(reversed(usable))
    labels = [str(r.get("symbol")) for r in usable]
    values = [float(r["upside"]) * 100 for r in usable]
    figure, axes = _new_figure(height=max(3.0, 0.32 * len(usable) + 1.2))
    y = range(len(usable))
    axes.barh(
        list(y), values, height=0.6,
        color=[POSITIVE if v >= 0 else NEGATIVE for v in values], zorder=3,
    )
    for index, row in enumerate(usable):
        low, high, price = row.get("target_low"), row.get("target_high"), row.get("price")
        if low and high and price:
            lo = (low / price - 1.0) * 100
            hi = (high / price - 1.0) * 100
            axes.plot([lo, hi], [index, index], color=NEUTRAL, linewidth=1.0, zorder=4)
            for edge in (lo, hi):
                axes.plot([edge, edge], [index - 0.16, index + 0.16],
                          color=NEUTRAL, linewidth=1.0, zorder=4)
    axes.axvline(0, color=INK, linewidth=0.8, zorder=2)
    axes.set_yticks(list(y))
    axes.set_yticklabels(labels, fontsize=8)
    axes.set_xlabel("Implied move to consensus target (%)", color=INK, fontsize=9)
    return _finish(figure, axes, title, source, dpi)


# --- 6. index sensitivity -----------------------------------------------------


def chart_scenarios(
    fund: str,
    benchmark: str,
    scenarios: Sequence[Mapping[str, Any]],
    beta: float | None,
    dpi: int = DEFAULT_DPI,
) -> str:
    """Modeled fund response across the index-move grid (linear approximation)."""
    title = f"Modeled {fund} response to {benchmark} moves (linear β approximation)"
    source = (
        f"First-order approximation: fund move = β ({beta:.2f}) × index move. "
        "Ignores idiosyncratic risk, non-linearity and changing correlations. "
        "NOT a forecast." if beta is not None else "Beta unavailable."
    )
    usable = [s for s in scenarios if s.get("fund_move") is not None]
    if (bad := _guard(title, bool(usable), "Beta unavailable, so no sensitivity grid.", dpi)):
        return bad
    figure, axes = _new_figure(height=3.6)
    x = [float(s["index_move"]) * 100 for s in usable]
    y = [float(s["fund_move"]) * 100 for s in usable]
    axes.plot(x, y, color=FUND_COLOR, marker="o", linewidth=1.6, zorder=3, label=fund)
    axes.plot(x, x, color=NEUTRAL, linestyle="--", linewidth=1.0, zorder=2, label=f"{benchmark} (1:1)")
    axes.axhline(0, color=INK, linewidth=0.7)
    axes.axvline(0, color=INK, linewidth=0.7)
    for xi, yi in zip(x, y):
        axes.annotate(f"{yi:+.1f}%", (xi, yi), textcoords="offset points",
                      xytext=(0, 7), ha="center", fontsize=7, color=INK)
    axes.set_xlabel(f"{benchmark} move (%)", color=INK, fontsize=9)
    axes.set_ylabel(f"Modeled {fund} move (%)", color=INK, fontsize=9)
    axes.legend(frameon=False, fontsize=8, loc="upper left")
    return _finish(figure, axes, title, source, dpi)


# --- 7. sector allocation -----------------------------------------------------


def chart_sector_allocation(
    fund: str,
    fund_weights: Mapping[str, float] | None,
    benchmark: str | None = None,
    benchmark_weights: Mapping[str, float] | None = None,
    dpi: int = DEFAULT_DPI,
) -> str:
    """Sector exposure, fund vs benchmark."""
    title = "Sector allocation"
    source = "Source: Yahoo Finance fund sector weightings, as reported by the issuer."
    if (bad := _guard(title, bool(fund_weights), "Sector weightings unavailable for this fund.", dpi)):
        return bad
    sectors = sorted(fund_weights, key=lambda s: fund_weights[s], reverse=True)
    labels = [s.replace("_", " ").title() for s in sectors]
    figure, axes = _new_figure(height=max(3.2, 0.34 * len(sectors) + 1.2))
    y = np.arange(len(sectors))
    height = 0.38 if benchmark_weights else 0.62
    axes.barh(
        y + (height / 2 if benchmark_weights else 0),
        [fund_weights[s] * 100 for s in sectors],
        height=height, color=FUND_COLOR, label=fund, zorder=3,
    )
    if benchmark_weights:
        axes.barh(
            y - height / 2,
            [benchmark_weights.get(s, 0.0) * 100 for s in sectors],
            height=height, color=series_color(benchmark or "bench", fund),
            label=benchmark, zorder=3,
        )
        axes.legend(frameon=False, fontsize=8, loc="lower right")
    axes.set_yticks(y)
    axes.set_yticklabels(labels, fontsize=8)
    axes.set_xlabel("Portfolio weight (%)", color=INK, fontsize=9)
    return _finish(figure, axes, title, source, dpi)


# --- 8. correlation heatmap ---------------------------------------------------


def chart_correlation(
    symbols: Sequence[str],
    matrix: Sequence[Sequence[float | None]],
    average: float | None = None,
    frequency: str = "weekly",
    dpi: int = DEFAULT_DPI,
) -> str:
    """Pairwise return-correlation heatmap among the largest holdings."""
    title = "Return correlation among largest holdings"
    average_text = f" Average pairwise correlation: {average:.2f}." if average is not None else ""
    source = (
        f"Source: Yahoo Finance adjusted close, {frequency} returns.{average_text} "
        "High average correlation means diversification is weaker than the holding count implies."
    )
    if (bad := _guard(title, bool(matrix) and len(symbols) >= 2,
                      "Insufficient overlapping history to compute correlations.", dpi)):
        return bad
    size = max(4.2, 0.42 * len(symbols) + 1.6)
    figure = Figure(figsize=(size, size * 0.86), facecolor="white")
    axes = figure.add_subplot(111)
    data = np.array([[np.nan if v is None else v for v in row] for row in matrix], dtype=float)
    image = axes.imshow(data, cmap="RdYlBu_r", vmin=-1, vmax=1)
    axes.set_xticks(range(len(symbols)))
    axes.set_yticks(range(len(symbols)))
    axes.set_xticklabels(symbols, rotation=90, fontsize=7, color=INK)
    axes.set_yticklabels(symbols, fontsize=7, color=INK)
    for i in range(len(symbols)):
        for j in range(len(symbols)):
            if not np.isnan(data[i][j]):
                axes.text(
                    j, i, f"{data[i][j]:.2f}", ha="center", va="center", fontsize=6,
                    color="white" if abs(data[i][j]) > 0.6 else INK,
                )
    bar = figure.colorbar(image, ax=axes, fraction=0.046, pad=0.04)
    bar.ax.tick_params(labelsize=7, colors=INK)
    return _finish(figure, axes, title, source, dpi)


# --- 9. fundamental comparison ------------------------------------------------


def chart_fundamentals(
    fund: str,
    fund_values: Mapping[str, float | None],
    benchmark: str | None,
    benchmark_values: Mapping[str, float | None] | None,
    dpi: int = DEFAULT_DPI,
) -> str:
    """Fund vs benchmark on headline fundamentals (small multiples)."""
    title = "Weighted fundamentals: fund vs benchmark"
    source = (
        "P/E aggregated by weighted harmonic mean; margins/ROE/yield by weighted mean. "
        "Loss-makers and negative-equity names excluded and disclosed in the tables."
    )
    metrics = [
        ("pe_forward", "Forward P/E", 1.0),
        ("pb", "Price / book", 1.0),
        ("roe", "ROE (%)", 100.0),
        ("dividend_yield", "Dividend yield (%)", 100.0),
    ]
    usable = [m for m in metrics if fund_values.get(m[0]) is not None]
    if (bad := _guard(title, bool(usable), "No weighted fundamentals could be computed.", dpi)):
        return bad
    figure = Figure(figsize=(9.0, 3.0), facecolor="white")
    axes_list = figure.subplots(1, len(usable)) if len(usable) > 1 else [figure.add_subplot(111)]
    if len(usable) == 1:
        axes_list = [axes_list[0]] if isinstance(axes_list, (list, np.ndarray)) else [axes_list]
    for axes, (key, label, scale) in zip(np.atleast_1d(axes_list), usable):
        axes.set_facecolor("white")
        for spine in ("top", "right"):
            axes.spines[spine].set_visible(False)
        names = [fund]
        values = [float(fund_values[key]) * scale]
        colors = [FUND_COLOR]
        bench_value = (benchmark_values or {}).get(key)
        if benchmark and bench_value is not None:
            names.append(benchmark)
            values.append(float(bench_value) * scale)
            colors.append(series_color(benchmark, fund))
        axes.bar(names, values, color=colors, width=0.55, zorder=3)
        for index, value in enumerate(values):
            axes.text(index, value, f"{value:.1f}", ha="center", va="bottom",
                      fontsize=8, color=INK)
        axes.set_title(label, fontsize=9, color=INK)
        axes.tick_params(colors=INK, labelsize=8)
        axes.grid(True, axis="y", color=GRID, linewidth=0.6)
        axes.set_axisbelow(True)
    figure.suptitle(title, fontsize=11, color=INK, x=0.01, ha="left")
    figure.text(0.005, 0.005, source, fontsize=6.5, color=NEUTRAL, ha="left", va="bottom")
    figure.tight_layout(rect=(0, 0.06, 1, 0.94))
    return _to_base64(figure, dpi)
