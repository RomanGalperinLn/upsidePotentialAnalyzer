"""Single-security composition — the click-through holding detail (pure, §3).

This is a *composition* feature, not new analytics: it surfaces the per-holding
numbers the engine already produces (target/upside/dispersion/count/PE/market
cap come straight from the holdings-table row, so they can never diverge from
it — the §8.2 consistency guarantee) and assembles a few reused analytics for
one symbol (beta to the fund and to the benchmark with R², annualized
volatility, a rebased price history vs the fund and its benchmark, and the
window contribution). No new provider, no scoring, no forecast (§4/§5).

Pure: price/return series and any fundamentals are fetched by the provider layer
and passed in; a run-id/token guard against stale renders lives in the UI layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

import pandas as pd

from . import analytics as an

# --- compliance caveats (fixed boilerplate; pass the banned-phrase filter) ---
R2_CAVEAT = (
    "Beta describes how this holding has moved relative to the fund/market in "
    "the past, not a forecast; a low R² means the reference explains little of "
    "its movement."
)
TARGET_CAVEAT = (
    "Analyst price targets are third-party opinion (~12-month horizon), a "
    "screening signal only — not a valuation and not investment guidance."
)
PAST_PERF_CAVEAT = (
    "Historical contribution and price history are past performance and do not "
    "indicate future results."
)


def cross_fund_context(
    symbol: str,
    *,
    current_fund: str,
    session_funds: Mapping[str, Mapping[str, float]] | None = None,
    portfolio_exposure: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """"You also hold this via [funds] — combined exposure X%" (§3.6, reuse-only).

    ``portfolio_exposure`` is a look-through exposure entry for the symbol
    (``{"total_weight", "sources": [{source, weight}]}``) from the v6/v2 math —
    its ``total_weight`` is the genuine combined exposure. ``session_funds`` maps
    other analyzed funds (this session) to their {symbol: weight} holdings; a
    symbol appearing in them is listed (no fabricated combined number). Returns
    None when the symbol is held only in ``current_fund``.
    """
    sym = symbol.upper()
    funds: list[str] = []
    combined: float | None = None
    if portfolio_exposure:
        combined = portfolio_exposure.get("total_weight")
        for s in portfolio_exposure.get("sources", []) or []:
            src = str(s.get("source"))
            if src not in ("direct", current_fund.upper()) and src not in funds:
                funds.append(src)
    if session_funds:
        for fund, holdings in session_funds.items():
            if fund.upper() == current_fund.upper():
                continue
            if any(str(k).upper() == sym for k in holdings) and fund not in funds:
                funds.append(fund)
    if not funds and combined is None:
        return None
    return {"funds": funds, "combined_exposure": combined}


def is_row_analyzable(row: Mapping[str, Any]) -> bool:
    """True if a holdings row supports a security-level detail view (§1.2/1.3):
    an equity line with a symbol and positive weight. Cash/derivative/negative
    lines are not clickable and get a short 'no analysis' state instead."""
    symbol = str(row.get("symbol") or "").strip()
    if not symbol:
        return False
    if "non-equity" in (row.get("flags") or []):
        return False
    qt = str(row.get("quote_type") or "").upper()
    if qt and qt not in ("EQUITY",):
        return False
    weight = row.get("weight")
    return weight is None or weight > 0


def holdings_table_split(
    rows: list[Mapping[str, Any]],
    *,
    default_count: int = 25,
    coverage: float = 0.90,
    use_coverage: bool = False,
    total_holdings_count: int | None = None,
    unanalyzed_tail: float | None = None,
) -> dict[str, Any]:
    """Split the analyzed rows into a readable default + a "show all" remainder
    (§1.1). Discloses both the analyzed shown/hidden weight AND the unanalyzed
    tail (holdings the fund has but v2 depth never analyzed). Never dumps every
    row unprompted; never hides that they exist.
    """
    ordered = sorted(rows, key=lambda r: -(r.get("weight") or 0.0))
    n = len(ordered)
    if use_coverage:
        cum = 0.0
        k = 0
        for r in ordered:
            cum += r.get("weight") or 0.0
            k += 1
            if cum >= coverage:
                break
        k = max(1, min(k, n))
    else:
        k = min(default_count, n)
    shown, hidden = ordered[:k], ordered[k:]
    shown_weight = sum(r.get("weight") or 0.0 for r in shown)
    hidden_weight = sum(r.get("weight") or 0.0 for r in hidden)
    # unanalyzed tail = fund holdings that were never analyzed (beyond the depth)
    tail_count = (total_holdings_count - n) if (total_holdings_count and total_holdings_count > n) else 0
    note = f"top {len(shown)} shown = {shown_weight * 100:.0f}% of fund"
    if hidden:
        note += f"; {len(hidden)} more analyzed = {hidden_weight * 100:.0f}%"
    if tail_count > 0 and unanalyzed_tail:
        note += f"; {tail_count} more holdings not analyzed = {unanalyzed_tail * 100:.0f}%"
    return {
        "shown": [dict(r) for r in shown],
        "hidden": [dict(r) for r in hidden],
        "shown_count": len(shown), "hidden_count": len(hidden),
        "analyzed_count": n, "shown_weight": shown_weight, "hidden_weight": hidden_weight,
        "unanalyzed_count": tail_count, "unanalyzed_tail": unanalyzed_tail,
        "coverage_note": note,
        "analyzable": {str(r.get("symbol")): is_row_analyzable(r) for r in ordered if r.get("symbol")},
    }


@dataclass
class HoldingDetail:
    """Composed descriptive analytics for one security within a fund (§3)."""

    symbol: str
    name: str | None
    sector: str | None
    weight_in_fund: float | None
    price: float | None
    as_of: str | None
    fund_symbol: str
    benchmark_symbol: str | None
    window: str
    # -- analyst view (verbatim from the holdings row → consistency) ----------
    target: float | None = None
    upside: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    target_stat: str | None = None
    n_analysts: int | None = None
    dispersion: float | None = None
    flags: list[str] = field(default_factory=list)
    # -- fundamentals (row-level always; optional richer FMP block) -----------
    forward_pe: float | None = None
    trailing_pe: float | None = None
    market_cap: float | None = None
    fundamentals: dict[str, Any] | None = None
    fundamentals_note: str | None = None
    # -- sensitivity (reused analytics) ---------------------------------------
    beta_to_fund: float | None = None
    r2_to_fund: float | None = None
    beta_to_benchmark: float | None = None
    r2_to_benchmark: float | None = None
    volatility_annual: float | None = None
    observations: int = 0
    # -- history (rebased) + contribution -------------------------------------
    rebased: dict[str, Any] | None = None
    contribution: float | None = None
    window_return: float | None = None
    # -- cross-fund context (reused look-through) -----------------------------
    also_held_in: list[str] = field(default_factory=list)
    combined_exposure: float | None = None
    analyzable: bool = True
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "symbol", "name", "sector", "weight_in_fund", "price", "as_of",
            "fund_symbol", "benchmark_symbol", "window",
            "target", "upside", "target_low", "target_high", "target_stat",
            "n_analysts", "dispersion", "flags",
            "forward_pe", "trailing_pe", "market_cap", "fundamentals", "fundamentals_note",
            "beta_to_fund", "r2_to_fund", "beta_to_benchmark", "r2_to_benchmark",
            "volatility_annual", "observations",
            "rebased", "contribution", "window_return",
            "also_held_in", "combined_exposure", "analyzable", "caveats",
        )}


def _regress_pair(sym_returns, ref_returns, frequency):
    if ref_returns is None or sym_returns is None:
        return None, None, 0
    reg = an.regress(sym_returns, ref_returns, 0.0, frequency)
    return reg.beta, reg.r_squared, reg.observations


def _rebased_series(prices: pd.Series | None, window: str):
    if prices is None:
        return None
    sliced = an.window_slice(prices, window)
    if len(sliced) < 2:
        return None
    return an.rebase(sliced, 100.0)


def compose_holding_detail(
    row: Mapping[str, Any],
    *,
    fund_symbol: str,
    benchmark_symbol: str | None,
    window: str = "1Y",
    frequency: str = "weekly",
    symbol_prices: pd.Series | None = None,
    fund_prices: pd.Series | None = None,
    benchmark_prices: pd.Series | None = None,
    as_of: str | None = None,
    fundamentals: dict[str, Any] | None = None,
    fundamentals_configured: bool = False,
    cross_fund: Mapping[str, Any] | None = None,
) -> HoldingDetail:
    """Compose the detail view for one holding (§3).

    Analyst + row-level fundamentals fields are copied VERBATIM from ``row`` (so
    they equal the holdings table exactly); beta/R²/volatility/rebased-history/
    contribution are computed from the injected price series with the reused
    analytics. Non-equity/non-analyzable rows return an ``analyzable=False`` shell.
    """
    symbol = str(row.get("symbol") or "")
    non_equity = "non-equity" in (row.get("flags") or []) or (row.get("quote_type") and
                                                              str(row.get("quote_type")).upper() not in ("EQUITY", ""))
    detail = HoldingDetail(
        symbol=symbol, name=row.get("name"), sector=row.get("sector"),
        weight_in_fund=row.get("weight"), price=row.get("price"),
        as_of=as_of, fund_symbol=fund_symbol.upper(),
        benchmark_symbol=(benchmark_symbol.upper() if benchmark_symbol else None), window=window,
        # analyst view — verbatim from the row (consistency guarantee)
        target=row.get("target"), upside=row.get("upside"),
        target_low=row.get("target_low"), target_high=row.get("target_high"),
        target_stat=row.get("target_stat"), n_analysts=row.get("n_analysts"),
        dispersion=row.get("dispersion"), flags=list(row.get("flags") or []),
        # row-level fundamentals (always available from the quote)
        forward_pe=row.get("forward_pe"), trailing_pe=row.get("trailing_pe"),
        market_cap=row.get("market_cap"),
    )
    if non_equity or not symbol:
        detail.analyzable = False
        detail.caveats.append("No security-level analysis available for this line "
                              "(non-equity / cash / derivative).")
        return detail

    # -- sensitivity: beta to fund + benchmark, volatility --------------------
    sym_returns = an.to_returns(an.window_slice(symbol_prices, window), frequency) if symbol_prices is not None else None
    fund_returns = an.to_returns(an.window_slice(fund_prices, window), frequency) if fund_prices is not None else None
    bench_returns = an.to_returns(an.window_slice(benchmark_prices, window), frequency) if benchmark_prices is not None else None
    detail.beta_to_fund, detail.r2_to_fund, obs_f = _regress_pair(sym_returns, fund_returns, frequency)
    detail.beta_to_benchmark, detail.r2_to_benchmark, obs_b = _regress_pair(sym_returns, bench_returns, frequency)
    detail.observations = max(obs_f, obs_b)
    if sym_returns is not None and len(sym_returns) >= 2:
        detail.volatility_annual = an.annualized_volatility(sym_returns, frequency)

    # -- rebased history + window contribution --------------------------------
    rebased = _build_rebased(symbol_prices, fund_prices, benchmark_prices,
                             symbol, fund_symbol, benchmark_symbol, window)
    detail.rebased = rebased
    win_ret = an.period_return(symbol_prices, window) if symbol_prices is not None else None
    detail.window_return = win_ret
    if win_ret is not None and detail.weight_in_fund is not None:
        detail.contribution = float(detail.weight_in_fund) * float(win_ret)

    # -- fundamentals block (reuse-only) --------------------------------------
    if fundamentals:
        detail.fundamentals = fundamentals
    elif not fundamentals_configured:
        detail.fundamentals_note = ("Fundamentals require a configured data provider "
                                    "(e.g. FMP); showing quote-level metrics only.")

    # -- cross-fund context (reused look-through) -----------------------------
    if cross_fund:
        detail.also_held_in = list(cross_fund.get("funds") or [])
        detail.combined_exposure = cross_fund.get("combined_exposure")

    detail.caveats = [TARGET_CAVEAT, R2_CAVEAT, PAST_PERF_CAVEAT]
    return detail


def _build_rebased(symbol_prices, fund_prices, benchmark_prices, symbol, fund_symbol,
                   benchmark_symbol, window) -> dict[str, Any] | None:
    """Symbol/fund/benchmark rebased to 100 over the common window (§3.3)."""
    sym = _rebased_series(symbol_prices, window)
    if sym is None:
        return None
    series: dict[str, pd.Series] = {symbol: sym}
    fund_r = _rebased_series(fund_prices, window)
    if fund_r is not None:
        series[fund_symbol.upper()] = fund_r
    bench_r = _rebased_series(benchmark_prices, window) if benchmark_symbol else None
    if bench_r is not None:
        series[benchmark_symbol.upper()] = bench_r
    aligned = an.align(*series.values())
    if not aligned or aligned[0].empty:
        return None
    # re-rebase after alignment so all lines start at 100 on the common first date
    keys = list(series.keys())
    out: dict[str, Any] = {"dates": [str(i)[:10] for i in aligned[0].index]}
    for key, s in zip(keys, aligned):
        out[key] = [round(float(v), 3) for v in an.rebase(s, 100.0).tolist()]
    out["order"] = keys
    return out
