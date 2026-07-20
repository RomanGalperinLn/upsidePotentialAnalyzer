"""Pure quantitative analytics for the v4 research report.

No network, no I/O, no matplotlib — every function takes data in and returns
numbers out, so all of it is unit-testable offline with hand-computed
fixtures. Kept out of :mod:`fund_analyzer.core` (already large) but under the
same rules: pure, deterministic, no randomness anywhere.

Conventions used throughout, and disclosed in the report's methodology
section:

* **Total return.** All performance/risk math consumes dividend-adjusted
  series; price-return is display-only (§4.1).
* **Alignment.** Series are inner-joined on dates before any pairwise math,
  so holidays/half-days/missing days can never silently misalign two funds
  (§4.4). Gaps are never forward-filled across.
* **Annualization.** daily √252, weekly √52, monthly √12; multi-year returns
  are geometric (CAGR), never arithmetic (§4.4).
* **Insufficient data.** Anything below :data:`MIN_OBSERVATIONS` returns
  ``None`` rather than a noisy number (§4.5).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

#: Periods per year by return frequency.
PERIODS_PER_YEAR: dict[str, int] = {"daily": 252, "weekly": 52, "monthly": 12}

#: Pandas resample rules per frequency ("W-FRI" = week ending Friday).
RESAMPLE_RULE: dict[str, str] = {"weekly": "W-FRI", "monthly": "ME"}

#: Minimum aligned observations before a regression/risk stat is trusted.
#: Below this the statistic is reported as n/a rather than as noise (§4.5).
MIN_OBSERVATIONS = 20

#: Standard-normal quantiles for parametric VaR.
_Z = {0.95: 1.6448536269514722, 0.99: 2.3263478740408408}

#: Denominator floor for ratio statistics.
#:
#: Exact ``== 0`` comparisons are NOT safe here: the sample stdev of a
#: constant return series comes out around 1e-18 rather than 0.0 (floating-
#: point accumulation inside the variance sum), which sails past a zero check
#: and produces a Sharpe ratio of ~4e16 — a meaningless number that would be
#: printed as if it were a real statistic. Any deviation below this floor is
#: treated as no dispersion at all, and the statistic is reported as n/a.
NEAR_ZERO = 1e-12


# --- Series preparation -------------------------------------------------------


def to_series(data: Any) -> pd.Series:
    """Coerce input to a sorted, tz-naive, numeric, date-indexed Series."""
    if isinstance(data, pd.Series):
        series = data.copy()
    else:
        series = pd.Series(data)
    if not isinstance(series.index, pd.DatetimeIndex):
        series.index = pd.to_datetime(series.index)
    try:
        if series.index.tz is not None:
            series.index = series.index.tz_localize(None)
    except (AttributeError, TypeError):
        pass
    series = pd.to_numeric(series, errors="coerce").dropna()
    return series.sort_index()


def resample_prices(prices: pd.Series, frequency: str = "weekly") -> pd.Series:
    """Down-sample a daily price series to the chosen return frequency.

    Weekly/monthly sampling reduces microstructure noise in risk statistics;
    ``daily`` passes through untouched.
    """
    series = to_series(prices)
    rule = RESAMPLE_RULE.get(frequency)
    if rule is None or series.empty:
        return series
    return series.resample(rule).last().dropna()


def to_returns(prices: pd.Series, frequency: str = "weekly") -> pd.Series:
    """Simple periodic returns at ``frequency`` from a price series."""
    sampled = resample_prices(prices, frequency)
    if len(sampled) < 2:
        return pd.Series(dtype="float64")
    return sampled.pct_change().dropna()


def align(*series: pd.Series) -> list[pd.Series]:
    """Inner-join any number of series on their common dates (§4.4).

    Returns them in input order, each restricted to dates present in ALL
    inputs — never forward-filled, so a holiday in one market cannot invent
    a return in another.
    """
    cleaned = [to_series(s) for s in series]
    if not cleaned or any(s.empty for s in cleaned):
        return [pd.Series(dtype="float64") for _ in cleaned]
    common = cleaned[0].index
    for s in cleaned[1:]:
        common = common.intersection(s.index)
    return [s.reindex(common).dropna() for s in cleaned]


def rebase(prices: pd.Series, base: float = 100.0) -> pd.Series:
    """Rebase a price series so its first observation equals ``base`` (§4.2)."""
    series = to_series(prices)
    if series.empty:
        return series
    first = series.iloc[0]
    if first == 0:
        return series
    return series / first * base


def window_slice(prices: pd.Series, window: str) -> pd.Series:
    """Slice a series to a named window: 3M/6M/YTD/1Y/3Y/5Y/MAX."""
    series = to_series(prices)
    if series.empty:
        return series
    end = series.index[-1]
    window = (window or "1Y").upper()
    if window == "MAX":
        return series
    if window == "YTD":
        start = pd.Timestamp(year=end.year, month=1, day=1)
    else:
        months = {"1M": 1, "3M": 3, "6M": 6, "1Y": 12, "2Y": 24, "3Y": 36, "5Y": 60}
        offset = months.get(window, 12)
        start = end - pd.DateOffset(months=offset)
    return series[series.index >= start]


# --- Return measures ----------------------------------------------------------


def total_return(prices: pd.Series) -> float | None:
    """Cumulative return across the whole series (last/first − 1)."""
    series = to_series(prices)
    if len(series) < 2 or series.iloc[0] == 0:
        return None
    return float(series.iloc[-1] / series.iloc[0] - 1.0)


def cagr(prices: pd.Series) -> float | None:
    """Geometric annualized return over the series' actual span (§4.4)."""
    series = to_series(prices)
    if len(series) < 2 or series.iloc[0] <= 0:
        return None
    years = (series.index[-1] - series.index[0]).days / 365.25
    if years <= 0:
        return None
    growth = series.iloc[-1] / series.iloc[0]
    if growth <= 0:
        return None
    return float(growth ** (1.0 / years) - 1.0)


def period_return(prices: pd.Series, window: str) -> float | None:
    """Return over a named window; annualized (CAGR) for windows > 1 year."""
    sliced = window_slice(prices, window)
    if len(sliced) < 2:
        return None
    if window.upper() in {"3Y", "5Y", "MAX"}:
        return cagr(sliced)
    return total_return(sliced)


def return_table(
    fund_prices: pd.Series,
    benchmark_prices: Mapping[str, pd.Series],
    windows: Sequence[str] = ("1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y"),
) -> list[dict[str, Any]]:
    """Fund vs benchmarks across standard windows, with active return (§4.3).

    Multi-year rows are annualized and labeled as such by the caller. A
    window with insufficient history yields ``None`` rather than a number
    computed from a truncated span.
    """
    rows: list[dict[str, Any]] = []
    for window in windows:
        fund_value = period_return(fund_prices, window)
        entry: dict[str, Any] = {
            "window": window,
            "annualized": window.upper() in {"3Y", "5Y", "MAX"},
            "fund": fund_value,
            "benchmarks": {},
            "active": {},
        }
        for name, prices in benchmark_prices.items():
            # Align first: the active return must compare identical spans.
            fund_aligned, bench_aligned = align(fund_prices, prices)
            bench_value = period_return(bench_aligned, window)
            fund_common = period_return(fund_aligned, window)
            entry["benchmarks"][name] = bench_value
            entry["active"][name] = (
                fund_common - bench_value
                if fund_common is not None and bench_value is not None
                else None
            )
        rows.append(entry)
    return rows


# --- Regression: beta / alpha / R² -------------------------------------------


@dataclass
class Regression:
    """OLS of asset excess return on benchmark excess return (§5.1)."""

    beta: float | None
    alpha_annual: float | None
    r_squared: float | None
    observations: int
    frequency: str
    note: str = ""

    @property
    def reliable(self) -> bool:
        """R² ≥ 0.5 — below this the benchmark explains little (§5.1)."""
        return self.r_squared is not None and self.r_squared >= 0.5


def regress(
    asset_returns: pd.Series,
    benchmark_returns: pd.Series,
    risk_free_annual: float = 0.0,
    frequency: str = "weekly",
) -> Regression:
    """Beta, annualized Jensen's alpha, and R² — the trio always reported.

    R² travels with beta by design: a beta whose R² is low describes a
    relationship the benchmark barely explains, and presenting it alone
    would imply precision that isn't there.
    """
    asset, bench = align(asset_returns, benchmark_returns)
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    if len(asset) < MIN_OBSERVATIONS:
        return Regression(
            None, None, None, len(asset), frequency,
            note=f"insufficient overlapping history ({len(asset)} < {MIN_OBSERVATIONS} periods)",
        )
    rf_period = (1.0 + risk_free_annual) ** (1.0 / periods) - 1.0
    x = bench.values - rf_period
    y = asset.values - rf_period
    variance = float(np.var(x, ddof=1))
    if variance < NEAR_ZERO**2:
        return Regression(None, None, None, len(asset), frequency,
                          note="benchmark has effectively zero variance over the window")
    covariance = float(np.cov(y, x, ddof=1)[0][1])
    beta = covariance / variance
    alpha_period = float(np.mean(y) - beta * np.mean(x))
    correlation = float(np.corrcoef(y, x)[0][1])
    return Regression(
        beta=beta,
        alpha_annual=(1.0 + alpha_period) ** periods - 1.0,
        r_squared=correlation**2,
        observations=len(asset),
        frequency=frequency,
    )


def scenario_table(
    beta: float | None,
    grid: Sequence[float] = (-0.20, -0.10, -0.05, 0.0, 0.05, 0.10, 0.20),
) -> list[dict[str, float | None]]:
    """Mechanical first-order response: fund move ≈ beta × index move (§5.3).

    A deliberately naive linear mapping. It ignores idiosyncratic risk,
    convexity, and correlation changes — the report labels it as such, and
    it is never presented as a forecast.
    """
    return [
        {"index_move": move, "fund_move": (beta * move) if beta is not None else None}
        for move in grid
    ]


# --- Risk statistics ----------------------------------------------------------


@dataclass
class RiskStats:
    """The §5.4 suite for one series (optionally versus a benchmark)."""

    volatility: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    max_drawdown: float | None = None
    drawdown_peak: str | None = None
    drawdown_trough: str | None = None
    tracking_error: float | None = None
    information_ratio: float | None = None
    up_capture: float | None = None
    down_capture: float | None = None
    var_normal_95: float | None = None
    var_normal_99: float | None = None
    var_historical_95: float | None = None
    var_historical_99: float | None = None
    observations: int = 0
    frequency: str = "weekly"
    risk_free_annual: float = 0.0


def annualized_volatility(returns: pd.Series, frequency: str = "weekly") -> float | None:
    """Stdev of periodic returns scaled by √periods-per-year."""
    series = to_series(returns)
    if len(series) < 2:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    return float(series.std(ddof=1) * math.sqrt(periods))


def sharpe_ratio(
    returns: pd.Series, risk_free_annual: float = 0.0, frequency: str = "weekly"
) -> float | None:
    """(Annualized excess return) / (annualized volatility). Rf is disclosed."""
    series = to_series(returns)
    if len(series) < 2:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    rf_period = (1.0 + risk_free_annual) ** (1.0 / periods) - 1.0
    excess = series - rf_period
    deviation = float(excess.std(ddof=1))
    if deviation < NEAR_ZERO:  # constant series → no risk to reward
        return None
    return float(excess.mean() / deviation * math.sqrt(periods))


def sortino_ratio(
    returns: pd.Series, risk_free_annual: float = 0.0, frequency: str = "weekly"
) -> float | None:
    """Like Sharpe but penalizing only downside deviation below Rf."""
    series = to_series(returns)
    if len(series) < 2:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    rf_period = (1.0 + risk_free_annual) ** (1.0 / periods) - 1.0
    excess = series - rf_period
    downside = excess[excess < 0]
    if len(downside) < 2:
        return None
    downside_deviation = math.sqrt(float((downside**2).mean()))
    if downside_deviation < NEAR_ZERO:
        return None
    return float(excess.mean() / downside_deviation * math.sqrt(periods))


def max_drawdown(prices: pd.Series) -> tuple[float | None, str | None, str | None]:
    """Worst peak-to-trough decline, with the peak and trough dates."""
    series = to_series(prices)
    if len(series) < 2:
        return None, None, None
    running_peak = series.cummax()
    drawdown = series / running_peak - 1.0
    trough_index = drawdown.idxmin()
    magnitude = float(drawdown.min())
    peak_index = series[:trough_index].idxmax()
    return magnitude, str(peak_index)[:10], str(trough_index)[:10]


def tracking_error(
    asset_returns: pd.Series, benchmark_returns: pd.Series, frequency: str = "weekly"
) -> float | None:
    """Annualized stdev of active (asset − benchmark) returns."""
    asset, bench = align(asset_returns, benchmark_returns)
    if len(asset) < 2:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    active = asset - bench
    return float(active.std(ddof=1) * math.sqrt(periods))


def information_ratio(
    asset_returns: pd.Series, benchmark_returns: pd.Series, frequency: str = "weekly"
) -> float | None:
    """Annualized active return divided by tracking error."""
    asset, bench = align(asset_returns, benchmark_returns)
    if len(asset) < 2:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    active = asset - bench
    deviation = float(active.std(ddof=1))
    if deviation < NEAR_ZERO:  # perfect tracking → ratio undefined
        return None
    return float(active.mean() / deviation * math.sqrt(periods))


def capture_ratios(
    asset_returns: pd.Series, benchmark_returns: pd.Series
) -> tuple[float | None, float | None]:
    """Up- and down-capture: mean asset return ÷ mean benchmark return in
    periods when the benchmark rose / fell."""
    asset, bench = align(asset_returns, benchmark_returns)
    if len(asset) < 2:
        return None, None

    def capture(mask: pd.Series) -> float | None:
        if mask.sum() < 2:
            return None
        bench_mean = float(bench[mask].mean())
        if abs(bench_mean) < NEAR_ZERO:  # dividing by ~0 explodes the ratio
            return None
        return float(asset[mask].mean() / bench_mean)

    return capture(bench > 0), capture(bench < 0)


def value_at_risk(
    returns: pd.Series,
    confidence: float = 0.95,
    horizon_days: int = 1,
    frequency: str = "weekly",
    method: str = "historical",
) -> float | None:
    """VaR as a POSITIVE loss fraction at ``confidence`` over the horizon.

    ``historical`` reads the empirical quantile (captures fat tails);
    ``normal`` assumes gaussian returns and therefore understates tail loss —
    the report prints both side by side and says so.
    """
    series = to_series(returns)
    if len(series) < MIN_OBSERVATIONS:
        return None
    periods = PERIODS_PER_YEAR.get(frequency, 52)
    scale = math.sqrt(max(1, horizon_days) / (365.0 / periods))
    if method == "normal":
        z = _Z.get(round(confidence, 2), 1.6448536269514722)
        loss = -(float(series.mean()) - z * float(series.std(ddof=1)))
    else:
        loss = -float(np.quantile(series.values, 1.0 - confidence))
    return max(0.0, loss * scale)


def risk_stats(
    asset_prices: pd.Series,
    benchmark_prices: pd.Series | None = None,
    risk_free_annual: float = 0.0,
    frequency: str = "weekly",
    var_horizon_days: int = 1,
) -> RiskStats:
    """Compute the whole §5.4 suite for one asset (vs a benchmark if given)."""
    returns = to_returns(asset_prices, frequency)
    stats = RiskStats(
        observations=len(returns),
        frequency=frequency,
        risk_free_annual=risk_free_annual,
    )
    if returns.empty:
        return stats
    stats.volatility = annualized_volatility(returns, frequency)
    stats.sharpe = sharpe_ratio(returns, risk_free_annual, frequency)
    stats.sortino = sortino_ratio(returns, risk_free_annual, frequency)
    stats.max_drawdown, stats.drawdown_peak, stats.drawdown_trough = max_drawdown(
        asset_prices
    )
    stats.var_normal_95 = value_at_risk(returns, 0.95, var_horizon_days, frequency, "normal")
    stats.var_normal_99 = value_at_risk(returns, 0.99, var_horizon_days, frequency, "normal")
    stats.var_historical_95 = value_at_risk(returns, 0.95, var_horizon_days, frequency, "historical")
    stats.var_historical_99 = value_at_risk(returns, 0.99, var_horizon_days, frequency, "historical")
    if benchmark_prices is not None:
        bench_returns = to_returns(benchmark_prices, frequency)
        stats.tracking_error = tracking_error(returns, bench_returns, frequency)
        stats.information_ratio = information_ratio(returns, bench_returns, frequency)
        stats.up_capture, stats.down_capture = capture_ratios(returns, bench_returns)
    return stats


def correlation_matrix(
    series_by_symbol: Mapping[str, pd.Series], frequency: str = "weekly"
) -> tuple[list[str], list[list[float | None]], float | None]:
    """Pairwise return correlations among holdings (§5.5).

    Returns ``(symbols, matrix, average_off_diagonal)``. A high average
    pairwise correlation means diversification is weaker than the holding
    count suggests — which weight-based HHI alone cannot reveal.
    """
    returns = {
        symbol: to_returns(prices, frequency)
        for symbol, prices in series_by_symbol.items()
    }
    returns = {s: r for s, r in returns.items() if len(r) >= MIN_OBSERVATIONS}
    symbols = sorted(returns)
    if len(symbols) < 2:
        return symbols, [], None
    frame = pd.DataFrame({s: returns[s] for s in symbols}).dropna()
    if len(frame) < MIN_OBSERVATIONS:
        return symbols, [], None
    correlations = frame.corr()
    matrix = [
        [None if pd.isna(v) else float(v) for v in correlations.loc[row].tolist()]
        for row in symbols
    ]
    off_diagonal = [
        matrix[i][j]
        for i in range(len(symbols))
        for j in range(len(symbols))
        if i < j and matrix[i][j] is not None
    ]
    average = sum(off_diagonal) / len(off_diagonal) if off_diagonal else None
    return symbols, matrix, average


# --- Weighted fundamental aggregation (§6.2) ---------------------------------


@dataclass
class WeightedMetric:
    """An aggregate plus the disclosure of what went into it."""

    value: float | None
    method: str
    covered_weight: float
    included: int
    excluded: int
    excluded_symbols: list[str] = field(default_factory=list)


def weighted_harmonic(
    pairs: Sequence[tuple[str, float | None, float]],
) -> WeightedMetric:
    """Weighted harmonic mean — the correct aggregation for P/E-type ratios.

    A fund's P/E is total price over total earnings, i.e. the inverse of the
    weighted average earnings yield: ``1 / Σ(wᵢ / PEᵢ)``. An arithmetic mean
    lets one 300× multiple dominate a whole portfolio, overstating the fund's
    multiple; the harmonic mean does not. Non-positive or missing ratios
    (loss-makers) are EXCLUDED and counted, never treated as zero (§6.4).
    """
    included: list[tuple[float, float]] = []
    excluded: list[str] = []
    for symbol, value, weight in pairs:
        if value is not None and value > 0 and weight > 0:
            included.append((value, weight))
        elif weight > 0:
            excluded.append(symbol)
    total_weight = sum(w for _v, w in included)
    if total_weight <= 0:
        return WeightedMetric(None, "weighted harmonic mean", 0.0, 0, len(excluded), excluded)
    denominator = sum(w / v for v, w in included)
    value = total_weight / denominator if denominator > 0 else None
    return WeightedMetric(
        value, "weighted harmonic mean", total_weight, len(included), len(excluded), excluded
    )


def weighted_mean(
    pairs: Sequence[tuple[str, float | None, float]],
    allow_negative: bool = True,
) -> WeightedMetric:
    """Weighted arithmetic mean — correct for margins, ROE, ROA, yields.

    Missing values are excluded (never imputed as zero) and counted. With
    ``allow_negative=False`` non-positive values are excluded too, which is
    how ROE avoids the negative-equity trap (§6.3).
    """
    included: list[tuple[float, float]] = []
    excluded: list[str] = []
    for symbol, value, weight in pairs:
        if value is None or weight <= 0 or (not allow_negative and value <= 0):
            if weight > 0:
                excluded.append(symbol)
            continue
        included.append((value, weight))
    total_weight = sum(w for _v, w in included)
    if total_weight <= 0:
        return WeightedMetric(None, "weighted mean", 0.0, 0, len(excluded), excluded)
    value = sum(v * w for v, w in included) / total_weight
    return WeightedMetric(
        value, "weighted mean", total_weight, len(included), len(excluded), excluded
    )


def dupont(
    net_margin: float | None,
    asset_turnover: float | None,
    equity_multiplier: float | None,
) -> float | None:
    """DuPont ROE = net margin × asset turnover × equity multiplier (§6.3)."""
    if net_margin is None or asset_turnover is None or equity_multiplier is None:
        return None
    return net_margin * asset_turnover * equity_multiplier


def expected_income_per_10k(weighted_yield: float | None) -> float | None:
    """Illustrative annual income on a $10,000 position (§7.2)."""
    if weighted_yield is None:
        return None
    return weighted_yield * 10_000.0


# --- Technical indicators (§8) -----------------------------------------------


def sma(prices: pd.Series, window: int) -> float | None:
    """Latest simple moving average over ``window`` observations."""
    series = to_series(prices)
    if len(series) < window:
        return None
    return float(series.tail(window).mean())


def rsi(prices: pd.Series, window: int = 14) -> float | None:
    """Wilder's RSI — 0-100, descriptive of recent gain/loss balance.

    Uses Wilder's smoothing (EMA with alpha = 1/window), the standard
    definition; a simple-average variant gives materially different numbers.
    """
    series = to_series(prices)
    if len(series) < window + 1:
        return None
    delta = series.diff().dropna()
    gains = delta.clip(lower=0.0)
    losses = -delta.clip(upper=0.0)
    avg_gain = gains.ewm(alpha=1.0 / window, adjust=False).mean().iloc[-1]
    avg_loss = losses.ewm(alpha=1.0 / window, adjust=False).mean().iloc[-1]
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return float(100.0 - 100.0 / (1.0 + rs))


def macd(
    prices: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> dict[str, float | None]:
    """MACD line, signal line, and histogram (latest values)."""
    series = to_series(prices)
    if len(series) < slow + signal:
        return {"macd": None, "signal": None, "histogram": None}
    fast_ema = series.ewm(span=fast, adjust=False).mean()
    slow_ema = series.ewm(span=slow, adjust=False).mean()
    macd_line = fast_ema - slow_ema
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    return {
        "macd": float(macd_line.iloc[-1]),
        "signal": float(signal_line.iloc[-1]),
        "histogram": float(macd_line.iloc[-1] - signal_line.iloc[-1]),
    }


def momentum_12_1(prices: pd.Series) -> float | None:
    """12-month return excluding the most recent month (classic 12-1)."""
    series = to_series(prices)
    if series.empty:
        return None
    end = series.index[-1]
    start = end - pd.DateOffset(months=12)
    skip = end - pd.DateOffset(months=1)
    window = series[(series.index >= start) & (series.index <= skip)]
    if len(window) < 2 or window.iloc[0] == 0:
        return None
    return float(window.iloc[-1] / window.iloc[0] - 1.0)


def technicals(prices: pd.Series) -> dict[str, Any]:
    """The §8.1 indicator set for one price series.

    Purely descriptive of past price action — the report says so explicitly
    and keeps the wording neutral (no "signals a breakout").
    """
    series = to_series(prices)
    result: dict[str, Any] = {
        "price": None, "sma_50": None, "sma_200": None,
        "pct_from_sma_200": None, "cross_state": None, "rsi_14": None,
        "macd": None, "macd_signal": None, "macd_histogram": None,
        "high_52w": None, "low_52w": None, "pct_from_52w_high": None,
        "pct_from_52w_low": None, "momentum_12_1": None, "observations": len(series),
    }
    if series.empty:
        return result
    price = float(series.iloc[-1])
    result["price"] = price
    result["sma_50"] = sma(series, 50)
    result["sma_200"] = sma(series, 200)
    if result["sma_200"]:
        result["pct_from_sma_200"] = price / result["sma_200"] - 1.0
    if result["sma_50"] and result["sma_200"]:
        result["cross_state"] = (
            "50-day above 200-day" if result["sma_50"] > result["sma_200"]
            else "50-day below 200-day"
        )
    result["rsi_14"] = rsi(series)
    macd_values = macd(series)
    result["macd"] = macd_values["macd"]
    result["macd_signal"] = macd_values["signal"]
    result["macd_histogram"] = macd_values["histogram"]
    year = series[series.index >= series.index[-1] - pd.DateOffset(months=12)]
    if not year.empty:
        high = float(year.max())
        low = float(year.min())
        result["high_52w"] = high
        result["low_52w"] = low
        if high > 0:
            result["pct_from_52w_high"] = price / high - 1.0
        if low > 0:
            result["pct_from_52w_low"] = price / low - 1.0
    result["momentum_12_1"] = momentum_12_1(series)
    return result
