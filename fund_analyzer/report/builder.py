"""Research-report assembly (§9, §12-§14): compute, then render.

Split deliberately in two halves:

* :func:`compute_report` — PURE. Takes an already-fetched data bundle and
  produces every number the report shows. No network, no rendering, so the
  whole analytical surface is testable offline with fabricated bundles.
* :func:`render_html` — PURE. Turns that computed structure into a single
  self-contained HTML document (inline CSS, base64 charts, zero external
  requests).

The engine does all fetching and hands the bundle in, keeping this module
free of I/O.
"""

from __future__ import annotations

import html
import logging
from typing import Any, Mapping, Sequence

import pandas as pd

from .. import analytics as an
from ..benchmarks import BENCHMARK_FIT_CAVEAT
from . import charts
from .narrative import build_conclusion, check_compliance, render_conclusion_text
from .templates import DISCLAIMER, PERFORMANCE_NOTE, REPORT_CSS

log = logging.getLogger(__name__)

SIGNALS_CAVEAT = (
    "This is a factor screen ranking holdings by signal strength, not a "
    "prediction of returns. Signals are lagged (insider/13F filings) and "
    "reflect past positioning."
)

TECHNICAL_CAVEAT = (
    "Technical indicators describe past price action only. They are the "
    "least predictive content in this report and are presented without "
    "interpretation."
)

SCENARIO_CAVEAT = (
    "This table is a first-order linear approximation (fund move = beta × "
    "index move). It ignores idiosyncratic risk, non-linearity, and changing "
    "correlations, and is not a forecast."
)

SECTIONS = (
    "dashboard", "performance", "risk", "holdings", "fundamentals",
    "dividends", "technicals", "signals", "conclusion", "sources",
)


# --- helpers ------------------------------------------------------------------


def _esc(value: Any) -> str:
    return html.escape(str(value)) if value is not None else ""


def _pct(value: float | None, places: int = 1, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100.0:{'+' if signed else ''}.{places}f}%"


def _num(value: float | None, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:,.{places}f}"


def _cell(text: str, css: str = "") -> str:
    classes = css or ("na" if text == "n/a" else "")
    return f'<td class="{classes}">{text}</td>' if classes else f"<td>{text}</td>"


def _signed_cell(value: float | None, places: int = 1) -> str:
    if value is None:
        return '<td class="na">n/a</td>'
    css = "pos" if value >= 0 else "neg"
    return f'<td class="{css}">{value * 100.0:+.{places}f}%</td>'


# --- computation --------------------------------------------------------------


def compute_report(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Compute every figure in the report from a fetched data bundle.

    Expected bundle keys: ``fund``, ``generated_at``, ``analysis`` (v1/v2
    result), ``signals`` (v3 payload or None), ``fund_meta``, ``benchmarks``
    (list of Benchmark), ``history`` (symbol → history dict), ``holding_history``
    (symbol → history dict), ``fundamentals``, ``dividends``, ``config``.
    """
    config = dict(bundle.get("config") or {})
    frequency = str(config.get("return_frequency", "weekly"))
    window = str(config.get("perf_window", "1Y"))
    risk_free = float(config.get("risk_free_annual", 0.04))
    var_horizon = int(config.get("var_horizon_days", 5))
    dpi = int(config.get("chart_dpi", charts.DEFAULT_DPI))

    fund = str(bundle["fund"])
    analysis = dict(bundle.get("analysis") or {})
    signals = bundle.get("signals") or {}
    meta = dict(bundle.get("fund_meta") or {})
    benchmark_objects = list(bundle.get("benchmarks") or [])
    history = dict(bundle.get("history") or {})
    holding_history = dict(bundle.get("holding_history") or {})
    fundamentals = dict(bundle.get("fundamentals") or {})
    dividends = dict(bundle.get("dividends") or {})

    charts.reset_palette()
    result: dict[str, Any] = {
        "fund": fund,
        "fund_name": meta.get("name"),
        "generated_at": bundle.get("generated_at"),
        "window": window,
        "frequency": frequency,
        "risk_free_annual": risk_free,
        "meta": meta,
        "benchmarks": [
            {"symbol": b.symbol, "rationale": b.rationale, "role": b.role}
            for b in benchmark_objects
        ],
        "analysis": analysis,
        "warnings": list(analysis.get("warnings") or []),
        "charts": {},
        "sections_available": {},
    }

    fund_history = history.get(fund) or {}
    fund_prices = fund_history.get("total_return")
    if fund_prices is None:
        fund_prices = pd.Series(dtype="float64")
    result["fund_currency"] = fund_history.get("currency")
    result["price_as_of"] = fund_history.get("as_of")

    benchmark_prices: dict[str, pd.Series] = {}
    for entry in result["benchmarks"]:
        series = (history.get(entry["symbol"]) or {}).get("total_return")
        if series is not None and len(series) > 1:
            benchmark_prices[entry["symbol"]] = series
    primary = next(iter(benchmark_prices), None)
    result["primary_benchmark"] = primary

    # -- performance ---------------------------------------------------------
    windows = ("1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y")
    result["returns"] = an.return_table(fund_prices, benchmark_prices, windows)
    fund_window = an.window_slice(fund_prices, window)
    result["window_actual"] = (
        {"start": str(fund_window.index[0])[:10], "end": str(fund_window.index[-1])[:10],
         "observations": len(fund_window)}
        if len(fund_window) > 1 else None
    )
    # Disclose a truncated window: benchmarks with shorter history shrink the
    # comparable span, and pretending otherwise would overstate the sample.
    if primary and len(fund_window) > 1:
        aligned_fund, _aligned_bench = an.align(fund_window, an.window_slice(benchmark_prices[primary], window))
        if len(aligned_fund) < len(fund_window):
            result["window_truncated"] = {
                "requested": window,
                "start": str(aligned_fund.index[0])[:10] if len(aligned_fund) else None,
                "observations": len(aligned_fund),
            }

    # -- risk & sensitivity ---------------------------------------------------
    fund_returns = an.to_returns(fund_prices, frequency)
    result["regressions"] = {}
    result["risk"] = {}
    result["scenarios"] = {}
    for symbol, prices in benchmark_prices.items():
        bench_returns = an.to_returns(prices, frequency)
        regression = an.regress(fund_returns, bench_returns, risk_free, frequency)
        result["regressions"][symbol] = regression
        stats = an.risk_stats(fund_prices, prices, risk_free, frequency, var_horizon)
        result["risk"][symbol] = stats
        result["scenarios"][symbol] = an.scenario_table(regression.beta)

    # -- per-holding sensitivity ---------------------------------------------
    rows_ext = list(analysis.get("rows_ext") or [])
    primary_returns = (
        an.to_returns(benchmark_prices[primary], frequency) if primary else pd.Series(dtype="float64")
    )
    holding_betas: dict[str, dict[str, Any]] = {}
    for row in rows_ext:
        symbol = row.get("symbol")
        series = (holding_history.get(symbol) or {}).get("total_return")
        entry: dict[str, Any] = {"beta_benchmark": None, "r2_benchmark": None,
                                 "beta_fund": None, "note": ""}
        if series is not None and len(series) > 1:
            returns = an.to_returns(series, frequency)
            if primary:
                regression = an.regress(returns, primary_returns, risk_free, frequency)
                entry["beta_benchmark"] = regression.beta
                entry["r2_benchmark"] = regression.r_squared
                entry["note"] = regression.note
            to_fund = an.regress(returns, fund_returns, risk_free, frequency)
            entry["beta_fund"] = to_fund.beta
        else:
            entry["note"] = "no price history"
        holding_betas[symbol] = entry
    result["holding_betas"] = holding_betas
    # Contribution to fund beta: Σ (weight × holding beta) ≈ fund beta.
    contributions = [
        (row.get("weight") or 0.0) * holding_betas.get(row.get("symbol"), {}).get("beta_benchmark", 0.0)
        for row in rows_ext
        if holding_betas.get(row.get("symbol"), {}).get("beta_benchmark") is not None
    ]
    result["beta_contribution_sum"] = sum(contributions) if contributions else None

    # -- correlation ----------------------------------------------------------
    top_symbols = [r.get("symbol") for r in rows_ext[:15] if r.get("symbol")]
    correlation_input = {
        symbol: (holding_history.get(symbol) or {}).get("total_return")
        for symbol in top_symbols
        if (holding_history.get(symbol) or {}).get("total_return") is not None
    }
    symbols, matrix, average = an.correlation_matrix(correlation_input, frequency)
    result["correlation"] = {"symbols": symbols, "matrix": matrix, "average": average}

    # -- fundamentals ---------------------------------------------------------
    weight_pairs = lambda key, source: [  # noqa: E731 - local shorthand
        (r.get("symbol"), (source.get(r.get("symbol")) or {}).get(key), r.get("weight") or 0.0)
        for r in rows_ext
    ]
    result["fundamentals_rows"] = fundamentals
    result["weighted"] = {
        "pe_forward": an.weighted_harmonic(weight_pairs("pe_forward", fundamentals)),
        "pe_trailing": an.weighted_harmonic(weight_pairs("pe_trailing", fundamentals)),
        "pb": an.weighted_harmonic(weight_pairs("pb", fundamentals)),
        "ps": an.weighted_harmonic(weight_pairs("ps", fundamentals)),
        "ev_ebitda": an.weighted_harmonic(weight_pairs("ev_ebitda", fundamentals)),
        "roe": an.weighted_mean(weight_pairs("roe", fundamentals), allow_negative=False),
        "roa": an.weighted_mean(weight_pairs("roa", fundamentals), allow_negative=False),
        "equity_to_assets": an.weighted_mean(weight_pairs("equity_to_assets", fundamentals)),
        "net_margin": an.weighted_mean(weight_pairs("net_margin", fundamentals)),
        "gross_margin": an.weighted_mean(weight_pairs("gross_margin", fundamentals)),
        "debt_equity": an.weighted_mean(weight_pairs("debt_equity", fundamentals)),
        "revenue_growth": an.weighted_mean(weight_pairs("revenue_growth", fundamentals)),
    }

    # -- dividends ------------------------------------------------------------
    result["dividend_rows"] = dividends
    yield_pairs = [
        (r.get("symbol"), (dividends.get(r.get("symbol")) or {}).get("yield"), r.get("weight") or 0.0)
        for r in rows_ext
    ]
    weighted_yield = an.weighted_mean(yield_pairs)
    result["weighted_yield"] = weighted_yield
    result["income_per_10k"] = an.expected_income_per_10k(weighted_yield.value)
    fund_distribution = (dividends.get(fund) or {})
    result["fund_distribution_yield"] = fund_distribution.get("yield")

    # -- technicals -----------------------------------------------------------
    result["fund_technicals"] = an.technicals(fund_prices)
    result["holding_technicals"] = {
        symbol: an.technicals((holding_history.get(symbol) or {}).get("total_return", pd.Series(dtype="float64")))
        for symbol in [r.get("symbol") for r in rows_ext]
    }

    # -- signals --------------------------------------------------------------
    result["signals"] = signals

    # -- charts ---------------------------------------------------------------
    result["charts"]["performance"] = charts.chart_rebased_performance(
        fund, fund_prices, benchmark_prices, window, dpi
    )
    if primary:
        result["charts"]["excess"] = charts.chart_excess_return(
            fund, fund_prices, primary, benchmark_prices[primary], window, dpi
        )
        result["charts"]["drawdown"] = charts.chart_drawdown(
            fund, fund_prices, primary, benchmark_prices[primary], window, dpi
        )
        result["charts"]["beta"] = charts.chart_beta_scatter(
            fund, fund_returns, primary,
            an.to_returns(benchmark_prices[primary], frequency),
            result["regressions"][primary], dpi,
        )
        result["charts"]["scenarios"] = charts.chart_scenarios(
            fund, primary, result["scenarios"][primary],
            result["regressions"][primary].beta, dpi,
        )
    upside_rows = [
        {"symbol": r.get("symbol"), "upside": r.get("upside"), "price": r.get("price"),
         "target_low": r.get("target_low"), "target_high": r.get("target_high")}
        for r in rows_ext
    ]
    result["charts"]["upside"] = charts.chart_holding_upside(upside_rows, dpi=dpi)
    result["charts"]["sectors"] = charts.chart_sector_allocation(
        fund, meta.get("sector_weights"), primary,
        (bundle.get("benchmark_meta") or {}).get(primary, {}).get("sector_weights") if primary else None,
        dpi,
    )
    result["charts"]["correlation"] = charts.chart_correlation(
        symbols, matrix, average, frequency, dpi
    )
    benchmark_fundamentals = (bundle.get("benchmark_fundamentals") or {}).get(primary) if primary else None
    result["benchmark_fundamentals"] = benchmark_fundamentals
    result["charts"]["fundamentals"] = charts.chart_fundamentals(
        fund,
        {
            "pe_forward": result["weighted"]["pe_forward"].value,
            "pb": result["weighted"]["pb"].value,
            "roe": result["weighted"]["roe"].value,
            "dividend_yield": weighted_yield.value,
        },
        primary, benchmark_fundamentals, dpi,
    )

    # -- conclusion inputs ----------------------------------------------------
    one_year = next((r for r in result["returns"] if r["window"] == window), None) or {}
    regression = result["regressions"].get(primary) if primary else None
    risk = result["risk"].get(primary) if primary else None
    dispersions = [
        r.get("dispersion") for r in rows_ext if r.get("dispersion") is not None
    ]
    average_dispersion = sum(dispersions) / len(dispersions) if dispersions else None
    rollup = (signals or {}).get("rollup") or {}
    metrics = {
        "fund": fund,
        "window": window,
        "primary_benchmark": primary,
        "fund_return": one_year.get("fund"),
        "benchmark_return": (one_year.get("benchmarks") or {}).get(primary),
        "active_return": (one_year.get("active") or {}).get(primary),
        "beta": regression.beta if regression else None,
        "r_squared": regression.r_squared if regression else None,
        "alpha_annual": regression.alpha_annual if regression else None,
        "volatility": risk.volatility if risk else None,
        "max_drawdown": risk.max_drawdown if risk else None,
        "effective_n": analysis.get("effective_n"),
        "avg_correlation": average,
        "fund_pe": result["weighted"]["pe_forward"].value,
        "benchmark_pe": (benchmark_fundamentals or {}).get("pe_forward"),
        "fund_roe": result["weighted"]["roe"].value,
        "fund_roa": result["weighted"]["roa"].value,
        "roe_excluded": result["weighted"]["roe"].excluded,
        "blended_upside": analysis.get("blended_upside"),
        "coverage_of_analyzed": (
            analysis.get("coverage") / analysis.get("top_n_weight")
            if analysis.get("top_n_weight") else None
        ),
        "dispersion_label": (
            "wide" if average_dispersion and average_dispersion > 0.6
            else "moderate" if average_dispersion else "unreported"
        ),
        "dividend_yield": weighted_yield.value,
        "income_per_10k": result["income_per_10k"],
        "insider_buying_count": rollup.get("insider_buying_count"),
        "institutional_rising_count": rollup.get("institutional_rising_count"),
        "signals_scored": rollup.get("n_scored"),
        "unanalyzed_tail": analysis.get("unanalyzed_tail"),
    }
    result["conclusion_metrics"] = metrics
    result["conclusion"] = build_conclusion(metrics)
    return result


# --- rendering ----------------------------------------------------------------


def render_html(data: Mapping[str, Any], sections: Sequence[str] | None = None) -> str:
    """Render the computed report as one self-contained HTML document."""
    enabled = set(sections or SECTIONS)
    fund = _esc(data["fund"])
    parts: list[str] = []
    parts.append(f"<style>{REPORT_CSS}</style><div class='page'>")
    parts.extend(_render_header(data))
    parts.extend(_render_toc(enabled))
    if "dashboard" in enabled:
        parts.extend(_render_dashboard(data))
    if "performance" in enabled:
        parts.extend(_render_performance(data))
    if "risk" in enabled:
        parts.extend(_render_risk(data))
    if "holdings" in enabled:
        parts.extend(_render_holdings(data))
    if "fundamentals" in enabled:
        parts.extend(_render_fundamentals(data))
    if "dividends" in enabled:
        parts.extend(_render_dividends(data))
    if "technicals" in enabled:
        parts.extend(_render_technicals(data))
    if "signals" in enabled:
        parts.extend(_render_signals(data))
    if "conclusion" in enabled:
        parts.extend(_render_conclusion(data))
    if "sources" in enabled:
        parts.extend(_render_sources(data))
    parts.append(
        f"<footer>{_esc(DISCLAIMER)}<br>Generated by fund_analyzer for "
        f"{fund} on {_esc(data.get('generated_at'))}.</footer></div>"
    )
    body = "".join(parts)
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{fund} research report</title>"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"</head><body>{body}</body></html>\n"
    )


def _chart(data: Mapping[str, Any], key: str, alt: str) -> str:
    encoded = (data.get("charts") or {}).get(key)
    if not encoded:
        return ""
    return f'<img class="chart" alt="{_esc(alt)}" src="data:image/png;base64,{encoded}">'


def _render_header(data: Mapping[str, Any]) -> list[str]:
    name = data.get("fund_name")
    meta = data.get("meta") or {}
    bits = [f"Generated {_esc(data.get('generated_at'))}"]
    if data.get("price_as_of"):
        bits.append(f"prices as of {_esc(data['price_as_of'])}")
    if (data.get("analysis") or {}).get("holdings_as_of"):
        bits.append(f"holdings as of {_esc(data['analysis']['holdings_as_of'])}")
    if meta.get("category"):
        bits.append(_esc(meta["category"]))
    rows = "".join(
        f"<li><b>{_esc(b['symbol'])}</b> — {_esc(b['rationale'])}</li>"
        for b in data.get("benchmarks") or []
    )
    return [
        f"<h1>{_esc(data['fund'])} — Fund Research Report</h1>",
        f"<div class='sub'>{_esc(name) if name else ''}</div>",
        f"<div class='sub'>{' · '.join(bits)}</div>",
        f"<h3>Benchmarks used</h3><ul style='font-size:13px'>{rows}</ul>"
        f"<div class='caveat'>{_esc(BENCHMARK_FIT_CAVEAT)}</div>",
        f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>",
    ]


def _render_toc(enabled: set[str]) -> list[str]:
    labels = {
        "dashboard": "Executive dashboard", "performance": "Performance",
        "risk": "Risk &amp; sensitivity", "holdings": "Holdings detail",
        "fundamentals": "Fundamentals", "dividends": "Dividends",
        "technicals": "Technicals", "signals": "Signals",
        "conclusion": "Conclusion", "sources": "Sources &amp; methodology",
    }
    items = "".join(
        f'<li><a href="#{key}">{label}</a></li>'
        for key, label in labels.items() if key in enabled
    )
    return [f"<nav class='toc'><b>Contents</b><ol>{items}</ol></nav>"]


def _metric(value: str, label: str, context: str = "") -> str:
    ctx = f"<span class='ctx'>{_esc(context)}</span>" if context else ""
    return (
        f"<div class='metric'><span class='value'>{_esc(value)}</span>"
        f"<span class='label'>{_esc(label)}</span>{ctx}</div>"
    )


def _render_dashboard(data: Mapping[str, Any]) -> list[str]:
    analysis = data.get("analysis") or {}
    primary = data.get("primary_benchmark")
    regression = (data.get("regressions") or {}).get(primary)
    risk = (data.get("risk") or {}).get(primary)
    weighted = data.get("weighted") or {}
    window_row = next(
        (r for r in data.get("returns") or [] if r["window"] == data.get("window")), {}
    )
    cards = [
        _metric(_pct(analysis.get("blended_upside"), signed=True), "Weighted analyst upside",
                f"coverage {_pct(analysis.get('coverage'))} of fund"),
        _metric(_num(regression.beta if regression else None),
                f"Beta vs {primary or 'n/a'}",
                f"R² {_num(regression.r_squared if regression else None)}"),
        _metric(_pct(regression.alpha_annual if regression else None, signed=True),
                "Annualized alpha", "historical residual"),
        _metric(_pct(window_row.get("fund"), signed=True), f"{data.get('window')} total return",
                f"{primary or 'benchmark'}: {_pct((window_row.get('benchmarks') or {}).get(primary), signed=True)}"),
        _metric(_pct(risk.volatility if risk else None), "Annualized volatility",
                f"max drawdown {_pct(risk.max_drawdown if risk else None, signed=True)}"),
        _metric(_num(weighted.get("pe_forward").value if weighted.get("pe_forward") else None, 1),
                "Weighted forward P/E", "harmonic mean"),
        _metric(_pct(weighted.get("roe").value if weighted.get("roe") else None),
                "Weighted ROE",
                f"ROA {_pct(weighted.get('roa').value if weighted.get('roa') else None)}"),
        _metric(_pct(data.get("weighted_yield").value if data.get("weighted_yield") else None, 2),
                "Weighted dividend yield",
                f"≈ ${data.get('income_per_10k'):,.0f} / $10k" if data.get("income_per_10k") else ""),
        _metric(_num(analysis.get("effective_n"), 1), "Effective holdings (N)",
                f"HHI {_num(analysis.get('hhi'), 4)}"),
    ]
    rollup = ((data.get("signals") or {}).get("rollup") or {})
    if rollup.get("avg_percentile") is not None:
        cards.append(
            _metric(f"{rollup['avg_percentile']:.0f}th", "Average signal percentile",
                    f"{rollup.get('n_scored', 0)} holdings scored")
        )
    warnings = "".join(f"<div class='warn'>⚠ {_esc(w)}</div>" for w in data.get("warnings") or [])
    return [
        "<h2 id='dashboard' class='section'>Executive dashboard</h2>",
        f"<div class='grid'>{''.join(cards)}</div>",
        warnings,
        f"<div class='caveat'>{_esc(PERFORMANCE_NOTE)}</div>",
    ]


def _render_performance(data: Mapping[str, Any]) -> list[str]:
    benchmarks = [b["symbol"] for b in data.get("benchmarks") or []]
    header = "".join(f"<th>{_esc(b)}</th><th>Active</th>" for b in benchmarks)
    rows = []
    for row in data.get("returns") or []:
        label = row["window"] + (" (ann.)" if row["annualized"] else "")
        cells = [f'<td class="txt">{_esc(label)}</td>', _signed_cell(row.get("fund"))]
        for symbol in benchmarks:
            cells.append(_signed_cell((row.get("benchmarks") or {}).get(symbol)))
            cells.append(_signed_cell((row.get("active") or {}).get(symbol)))
        rows.append(f"<tr>{''.join(cells)}</tr>")
    actual = data.get("window_actual") or {}
    truncated = data.get("window_truncated")
    notes = [
        "All performance figures use <b>total-return</b> series (dividends "
        "reinvested), not price-only series.",
        f"Window actually used: {_esc(actual.get('start'))} → {_esc(actual.get('end'))} "
        f"({actual.get('observations', 0)} observations)." if actual else "",
        (
            f"<div class='warn'>⚠ The comparable window was truncated to "
            f"{truncated.get('observations')} observations starting "
            f"{_esc(truncated.get('start'))} because a benchmark has shorter "
            "history.</div>" if truncated else ""
        ),
    ]
    return [
        "<h2 id='performance' class='section'>Performance</h2>",
        "".join(f"<div class='legend'>{n}</div>" for n in notes if n),
        _chart(data, "performance", "Rebased total-return performance"),
        f"<table><thead><tr><th class='txt'>Period</th><th>{_esc(data['fund'])}</th>"
        f"{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>",
        f"<div class='caveat'>{_esc(PERFORMANCE_NOTE)}</div>",
        _chart(data, "excess", "Cumulative excess return"),
        _chart(data, "drawdown", "Drawdown"),
    ]


def _render_risk(data: Mapping[str, Any]) -> list[str]:
    parts = ["<h2 id='risk' class='section'>Risk &amp; sensitivity</h2>"]
    risk_free = data.get("risk_free_annual", 0.0)
    parts.append(
        f"<div class='legend'>Risk-free rate used: {_pct(risk_free, 2)} annual. "
        f"Return frequency: {_esc(data.get('frequency'))}, annualized accordingly. "
        "Beta is always shown with R²: a low R² means the benchmark explains "
        "little of the fund's movement.</div>"
    )
    rows = []
    for symbol, regression in (data.get("regressions") or {}).items():
        stats = (data.get("risk") or {}).get(symbol)
        reliability = "" if regression.reliable else " <span class='neg'>(low R²)</span>"
        rows.append(
            "<tr>"
            f"<td class='txt'>{_esc(symbol)}{reliability}</td>"
            f"<td>{_num(regression.beta)}</td>"
            f"<td>{_num(regression.r_squared)}</td>"
            f"{_signed_cell(regression.alpha_annual)}"
            f"<td>{_pct(stats.volatility if stats else None)}</td>"
            f"<td>{_num(stats.sharpe if stats else None)}</td>"
            f"<td>{_num(stats.sortino if stats else None)}</td>"
            f"<td>{_pct(stats.tracking_error if stats else None)}</td>"
            f"<td>{_num(stats.information_ratio if stats else None)}</td>"
            f"{_signed_cell(stats.max_drawdown if stats else None)}"
            f"<td>{_num(stats.up_capture if stats else None)}</td>"
            f"<td>{_num(stats.down_capture if stats else None)}</td>"
            f"<td>{_pct(stats.var_historical_95 if stats else None)}</td>"
            f"<td>{_pct(stats.var_historical_99 if stats else None)}</td>"
            f"<td>{_pct(stats.var_normal_95 if stats else None)}</td>"
            "</tr>"
        )
    parts.append(
        "<table><thead><tr><th class='txt'>vs benchmark</th><th>Beta</th><th>R²</th>"
        "<th>Alpha (ann.)</th><th>Volatility</th><th>Sharpe</th><th>Sortino</th>"
        "<th>Tracking err.</th><th>Info ratio</th><th>Max DD</th><th>Up capt.</th>"
        "<th>Down capt.</th><th>VaR 95 (hist)</th><th>VaR 99 (hist)</th>"
        f"<th>VaR 95 (norm)</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )
    drawdown_notes = [
        f"{_esc(symbol)}: peak {_esc(stats.drawdown_peak)} → trough {_esc(stats.drawdown_trough)}"
        for symbol, stats in (data.get("risk") or {}).items()
        if stats and stats.drawdown_peak
    ]
    if drawdown_notes:
        parts.append(f"<div class='legend'>Max-drawdown dates — {'; '.join(drawdown_notes)}.</div>")
    parts.append(
        "<div class='legend'>Normal (parametric) VaR assumes gaussian returns "
        "and therefore understates tail losses; the historical figure reads the "
        "empirical quantile. Both are shown for that reason. Horizon as configured.</div>"
    )
    parts.append(_chart(data, "beta", "Beta scatter"))

    primary = data.get("primary_benchmark")
    scenarios = (data.get("scenarios") or {}).get(primary) or []
    if scenarios:
        header = "".join(f"<th>{s['index_move'] * 100:+.0f}%</th>" for s in scenarios)
        cells = "".join(_signed_cell(s.get("fund_move")) for s in scenarios)
        parts.append(f"<h3>Index sensitivity vs {_esc(primary)}</h3>")
        parts.append(f"<div class='warn'>{_esc(SCENARIO_CAVEAT)}</div>")
        parts.append(
            f"<table><thead><tr><th class='txt'>{_esc(primary)} move</th>{header}</tr></thead>"
            f"<tbody><tr><td class='txt'>Modeled {_esc(data['fund'])} move</td>{cells}</tr>"
            "</tbody></table>"
        )
        parts.append(_chart(data, "scenarios", "Index sensitivity"))
    correlation = data.get("correlation") or {}
    if correlation.get("average") is not None:
        parts.append(
            f"<div class='legend'>Average pairwise correlation among the largest "
            f"holdings: {correlation['average']:.2f}. A high figure means "
            "diversification is weaker than the holding count implies.</div>"
        )
    parts.append(_chart(data, "correlation", "Holdings correlation heatmap"))
    return parts


def _render_holdings(data: Mapping[str, Any]) -> list[str]:
    analysis = data.get("analysis") or {}
    rows_ext = list(analysis.get("rows_ext") or [])
    fundamentals = data.get("fundamentals_rows") or {}
    dividends = data.get("dividend_rows") or {}
    betas = data.get("holding_betas") or {}
    technicals = data.get("holding_technicals") or {}
    signals = ((data.get("signals") or {}).get("scores") or {})
    primary = data.get("primary_benchmark") or "bench"

    body = []
    for row in rows_ext:
        symbol = row.get("symbol")
        f = fundamentals.get(symbol) or {}
        d = dividends.get(symbol) or {}
        b = betas.get(symbol) or {}
        t = technicals.get(symbol) or {}
        s = signals.get(symbol) or {}
        flags = ""
        for flag, glyph in (("suspect", "!"), ("few-analysts", "†"),
                            ("wide-dispersion", "~"), ("targets-disagree", "‡")):
            if flag in (row.get("flags") or []):
                flags += glyph
        if b.get("note") and b.get("beta_benchmark") is None:
            flags += "§"
        body.append(
            "<tr>"
            f"<td class='txt'>{_esc(symbol)}{flags}</td>"
            f"<td class='txt'>{_esc((row.get('sector') or f.get('sector') or '—'))}</td>"
            f"<td>{_pct(row.get('weight'), 2)}</td>"
            f"<td>{_num(row.get('price'))}</td>"
            f"<td>{_num(row.get('target'))}</td>"
            f"{_signed_cell(row.get('upside'))}"
            f"<td>{_num(row.get('n_analysts'), 0)}</td>"
            f"<td>{_num(d.get('indicated_annual'))}</td>"
            f"<td>{_pct(d.get('yield'), 2)}</td>"
            f"<td>{_num(f.get('pe_forward'), 1)}</td>"
            f"<td>{_num(f.get('pb'), 1)}</td>"
            f"<td>{_num(f.get('ev_ebitda'), 1)}</td>"
            f"<td>{_pct(f.get('roe'))}</td>"
            f"<td>{_pct(f.get('roa'))}</td>"
            f"<td>{_pct(f.get('equity_to_assets'))}</td>"
            f"<td>{_pct(f.get('net_margin'))}</td>"
            f"<td>{_num(f.get('debt_equity'))}</td>"
            f"<td>{_num(b.get('beta_benchmark'))}</td>"
            f"<td>{_num(b.get('r2_benchmark'))}</td>"
            f"<td>{_num(b.get('beta_fund'))}</td>"
            f"<td>{_num(t.get('rsi_14'), 0)}</td>"
            f"{_signed_cell(t.get('pct_from_sma_200'))}"
            f"{_signed_cell(t.get('pct_from_52w_high'))}"
            f"<td>{_num(s.get('percentile'), 0)}</td>"
            "</tr>"
        )
    groups = (
        "<tr><th class='group' colspan='3'>Identity</th>"
        "<th class='group' colspan='4'>Analyst upside</th>"
        "<th class='group' colspan='2'>Indicated dividend</th>"
        "<th class='group' colspan='8'>Valuation &amp; quality</th>"
        "<th class='group' colspan='3'>Sensitivity</th>"
        "<th class='group' colspan='3'>Technicals</th>"
        "<th class='group' colspan='1'>Signals</th></tr>"
    )
    header = (
        "<tr><th class='txt'>Symbol</th><th class='txt'>Sector</th><th>Weight</th>"
        "<th>Price</th><th>Target</th><th>Upside</th><th>Analysts</th>"
        "<th>Fwd div</th><th>Yield</th>"
        "<th>Fwd P/E</th><th>P/B</th><th>EV/EBITDA</th><th>ROE</th><th>ROA</th>"
        "<th>Equity/assets</th><th>Net margin</th><th>D/E</th>"
        f"<th>β vs {_esc(primary)}</th><th>R²</th><th>β vs fund</th>"
        "<th>RSI</th><th>vs 200DMA</th><th>vs 52w high</th><th>Pctile</th></tr>"
    )
    return [
        "<h2 id='holdings' class='section'>Holdings detail</h2>",
        "<div class='legend'>Sorted by weight. Every cell is n/a-safe; an "
        "absent figure means the data was unavailable, never zero.</div>",
        f"<table><thead>{groups}{header}</thead><tbody>{''.join(body)}</tbody></table>",
        "<div class='legend'>Flags: <b>!</b> suspect target/price ratio (excluded "
        "from the blend) · <b>†</b> fewer than three analysts · <b>~</b> wide "
        "analyst dispersion · <b>‡</b> data sources disagree on the target · "
        "<b>§</b> insufficient price history for a reliable beta.</div>",
        _chart(data, "upside", "Per-holding upside"),
    ]


def _weighted_row(label: str, metric: Any, formatter, benchmark_value=None) -> str:
    if metric is None:
        return ""
    excluded = (
        f"{metric.excluded} excluded" if metric.excluded else "none excluded"
    )
    bench_cell = f"<td>{formatter(benchmark_value)}</td>" if benchmark_value is not None else "<td class='na'>n/a</td>"
    return (
        f"<tr><td class='txt'>{_esc(label)}</td><td>{formatter(metric.value)}</td>"
        f"{bench_cell}<td class='txt'>{_esc(metric.method)}</td>"
        f"<td class='txt'>{_esc(excluded)}</td>"
        f"<td>{_pct(metric.covered_weight, 1)}</td></tr>"
    )


def _render_fundamentals(data: Mapping[str, Any]) -> list[str]:
    weighted = data.get("weighted") or {}
    bench = data.get("benchmark_fundamentals") or {}
    pct = lambda v: _pct(v)  # noqa: E731
    num = lambda v: _num(v, 1)  # noqa: E731
    rows = [
        _weighted_row("Forward P/E", weighted.get("pe_forward"), num, bench.get("pe_forward")),
        _weighted_row("Trailing P/E", weighted.get("pe_trailing"), num, bench.get("pe_trailing")),
        _weighted_row("Price / book", weighted.get("pb"), num, bench.get("pb")),
        _weighted_row("Price / sales", weighted.get("ps"), num, bench.get("ps")),
        _weighted_row("EV / EBITDA", weighted.get("ev_ebitda"), num, bench.get("ev_ebitda")),
        _weighted_row("Return on equity", weighted.get("roe"), pct, bench.get("roe")),
        _weighted_row("Return on assets", weighted.get("roa"), pct, bench.get("roa")),
        _weighted_row("Equity / assets", weighted.get("equity_to_assets"), pct, None),
        _weighted_row("Net margin", weighted.get("net_margin"), pct, bench.get("net_margin")),
        _weighted_row("Gross margin", weighted.get("gross_margin"), pct, None),
        _weighted_row("Debt / equity", weighted.get("debt_equity"), num, None),
        _weighted_row("Revenue growth", weighted.get("revenue_growth"), pct, None),
    ]
    roe_metric = weighted.get("roe")
    exclusion_note = ""
    if roe_metric is not None and roe_metric.excluded_symbols:
        exclusion_note = (
            "<div class='legend'>Excluded from the ROE aggregate (negative or "
            "unreported equity makes the ratio undefined — two negatives can "
            f"produce a spuriously positive figure): {_esc(', '.join(roe_metric.excluded_symbols))}.</div>"
        )
    return [
        "<h2 id='fundamentals' class='section'>Fundamentals</h2>",
        "<div class='legend'>Ratio aggregates use the <b>weighted harmonic "
        "mean</b> (equivalent to aggregating earnings yields and inverting), so "
        "a single extreme multiple cannot dominate the fund figure. Margins, "
        "returns and growth use a weighted mean. Loss-makers are excluded and "
        "counted rather than treated as zero. Financial-sector balance sheets "
        "are structurally different, which affects leverage comparisons.</div>",
        "<table><thead><tr><th class='txt'>Metric</th><th>Fund</th>"
        f"<th>{_esc(data.get('primary_benchmark') or 'Benchmark')}</th>"
        "<th class='txt'>Method</th><th class='txt'>Exclusions</th>"
        f"<th>Covered weight</th></tr></thead><tbody>{''.join(rows)}</tbody></table>",
        exclusion_note,
        _chart(data, "fundamentals", "Fundamental comparison"),
        _chart(data, "sectors", "Sector allocation"),
    ]


def _render_dividends(data: Mapping[str, Any]) -> list[str]:
    weighted = data.get("weighted_yield")
    fund_yield = data.get("fund_distribution_yield")
    rows = []
    dividends = data.get("dividend_rows") or {}
    for row in (data.get("analysis") or {}).get("rows_ext") or []:
        symbol = row.get("symbol")
        d = dividends.get(symbol) or {}
        rows.append(
            f"<tr><td class='txt'>{_esc(symbol)}</td><td>{_pct(row.get('weight'), 2)}</td>"
            f"<td>{_num(d.get('trailing_12m'))}</td>"
            f"<td>{_num(d.get('indicated_annual'))}</td>"
            f"<td>{_pct(d.get('yield'), 2)}</td>"
            f"<td>{_pct(d.get('payout_ratio'))}</td>"
            f"<td>{_num(d.get('growth_years'), 0)}</td>"
            f"<td class='txt'>{_esc(d.get('indicated_source') or '—')}</td></tr>"
        )
    comparison = ""
    if fund_yield is not None and weighted and weighted.value is not None:
        comparison = (
            f"<div class='legend'>The fund's own distribution yield "
            f"({_pct(fund_yield, 2)}) differs from the holdings-weighted yield "
            f"({_pct(weighted.value, 2)}): the former is what the fund actually "
            "pays out after fees, the latter is the gross yield of the "
            "underlying holdings. They are not interchangeable.</div>"
        )
    return [
        "<h2 id='dividends' class='section'>Dividends</h2>",
        "<div class='warn'>Indicated (forward) dividends are estimates based on "
        "the most recently declared rate. They are not guaranteed; dividends can "
        "be reduced or suspended at any time.</div>",
        f"<div class='grid'>{_metric(_pct(weighted.value if weighted else None, 2), 'Holdings-weighted yield', 'indicated basis')}"
        f"{_metric(_pct(fund_yield, 2), 'Fund distribution yield', 'net of fees')}"
        f"{_metric('$' + format(data.get('income_per_10k') or 0, ',.0f'), 'Illustrative income per $10,000', 'not a projection')}</div>",
        comparison,
        "<table><thead><tr><th class='txt'>Symbol</th><th>Weight</th>"
        "<th>Trailing 12M</th><th>Indicated annual</th><th>Yield</th>"
        "<th>Payout ratio</th><th>Growth yrs</th><th class='txt'>Indicated source</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>",
    ]


def _render_technicals(data: Mapping[str, Any]) -> list[str]:
    fund_tech = data.get("fund_technicals") or {}
    rows = []
    technicals = data.get("holding_technicals") or {}
    for row in (data.get("analysis") or {}).get("rows_ext") or []:
        symbol = row.get("symbol")
        t = technicals.get(symbol) or {}
        rows.append(
            f"<tr><td class='txt'>{_esc(symbol)}</td>"
            f"<td>{_num(t.get('rsi_14'), 0)}</td>"
            f"<td class='txt'>{_esc(t.get('cross_state') or '—')}</td>"
            f"{_signed_cell(t.get('pct_from_sma_200'))}"
            f"{_signed_cell(t.get('pct_from_52w_high'))}"
            f"{_signed_cell(t.get('pct_from_52w_low'))}"
            f"{_signed_cell(t.get('momentum_12_1'))}</tr>"
        )
    cards = "".join([
        _metric(_num(fund_tech.get("rsi_14"), 0), "Fund RSI(14)", "0-100 scale"),
        _metric(_esc(fund_tech.get("cross_state") or "n/a"), "50/200-day relationship"),
        _metric(_pct(fund_tech.get("pct_from_sma_200"), signed=True), "vs 200-day average"),
        _metric(_pct(fund_tech.get("pct_from_52w_high"), signed=True), "vs 52-week high"),
        _metric(_pct(fund_tech.get("momentum_12_1"), signed=True), "12-1 momentum", "excludes last month"),
    ])
    return [
        "<h2 id='technicals' class='section'>Technicals</h2>",
        f"<div class='warn'>{_esc(TECHNICAL_CAVEAT)}</div>",
        f"<div class='grid'>{cards}</div>",
        "<table><thead><tr><th class='txt'>Symbol</th><th>RSI(14)</th>"
        "<th class='txt'>50/200-day</th><th>vs 200DMA</th><th>vs 52w high</th>"
        "<th>vs 52w low</th><th>12-1 momentum</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>",
    ]


def _render_signals(data: Mapping[str, Any]) -> list[str]:
    signals = data.get("signals") or {}
    if not signals.get("available"):
        reason = signals.get("reason", "Signals were not fetched for this report.")
        return [
            "<h2 id='signals' class='section'>Signals</h2>",
            f"<div class='legend'>{_esc(reason)}</div>",
        ]
    rollup = signals.get("rollup") or {}
    weights = signals.get("weights") or {}
    rows = []
    for score in sorted(
        (signals.get("scores") or {}).values(),
        key=lambda s: (s.get("percentile") is None, -(s.get("percentile") or 0)),
    ):
        components = " · ".join(
            f"{c['key']} {c['score']:+.2f}×{(score.get('weights_used') or {}).get(c['key'], 0):.0%}"
            if c.get("available") and c.get("score") is not None else f"{c['key']} n/a"
            for c in score.get("components") or []
        )
        rows.append(
            f"<tr><td class='txt'>{_esc(score.get('symbol'))}</td>"
            f"<td>{_num(score.get('percentile'), 0)}</td>"
            f"<td>{_num(score.get('composite'))}</td>"
            f"<td class='txt'>{_esc(components)}</td></tr>"
        )
    return [
        "<h2 id='signals' class='section'>Signals</h2>",
        f"<div class='warn'>{_esc(SIGNALS_CAVEAT)}</div>",
        f"<div class='legend'>Source: {_esc(signals.get('source', 'unknown'))}. "
        f"Weight vector in use: {_esc(', '.join(f'{k}={v:g}' for k, v in weights.items()))}. "
        "Composites are renormalized over available components; missing data "
        "shows as n/a and is never imputed.</div>",
        f"<div class='grid'>{_signal_cards(rollup)}</div>",
        "<table><thead><tr><th class='txt'>Symbol</th><th>Percentile</th>"
        "<th>Composite</th><th class='txt'>Components (score × weight)</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>",
    ]


def write_csv_from_result(data: Mapping[str, Any], path: str) -> None:
    """Companion CSV of the holdings master table (§14.7).

    Raw values, not display strings, so the appendix is analyzable rather
    than merely readable.
    """
    import csv

    fundamentals = data.get("fundamentals_rows") or {}
    dividends = data.get("dividend_rows") or {}
    betas = data.get("holding_betas") or {}
    technicals = data.get("holding_technicals") or {}
    signals = ((data.get("signals") or {}).get("scores") or {})
    columns = [
        "symbol", "sector", "weight", "price", "target", "upside", "n_analysts",
        "indicated_dividend", "dividend_yield", "pe_forward", "pb", "ev_ebitda",
        "roe", "roa", "equity_to_assets", "net_margin", "debt_equity",
        "beta_benchmark", "r2_benchmark", "beta_fund", "rsi_14",
        "pct_from_sma_200", "pct_from_52w_high", "signal_percentile", "flags",
    ]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in (data.get("analysis") or {}).get("rows_ext") or []:
            symbol = row.get("symbol")
            f = fundamentals.get(symbol) or {}
            d = dividends.get(symbol) or {}
            b = betas.get(symbol) or {}
            t = technicals.get(symbol) or {}
            s = signals.get(symbol) or {}
            writer.writerow([
                symbol, row.get("sector") or f.get("sector"), row.get("weight"),
                row.get("price"), row.get("target"), row.get("upside"),
                row.get("n_analysts"), d.get("indicated_annual"), d.get("yield"),
                f.get("pe_forward"), f.get("pb"), f.get("ev_ebitda"), f.get("roe"),
                f.get("roa"), f.get("equity_to_assets"), f.get("net_margin"),
                f.get("debt_equity"), b.get("beta_benchmark"), b.get("r2_benchmark"),
                b.get("beta_fund"), t.get("rsi_14"), t.get("pct_from_sma_200"),
                t.get("pct_from_52w_high"), s.get("percentile"),
                "|".join(row.get("flags") or []),
            ])


def _signal_cards(rollup: Mapping[str, Any]) -> str:
    """Metric cards for the signals roll-up."""
    average = rollup.get("avg_percentile")
    average_text = f"{average:.0f}th" if average is not None else "n/a"
    return "".join([
        _metric(average_text, "Average percentile", "within this fund"),
        _metric(str(rollup.get("insider_buying_count", 0)), "Net insider buying"),
        _metric(str(rollup.get("institutional_rising_count", 0)), "Rising institutional"),
        _metric(str(rollup.get("bullish_consensus_count", 0)), "Bullish consensus"),
    ])


def _render_conclusion(data: Mapping[str, Any]) -> list[str]:
    sentences = data.get("conclusion") or []
    text = render_conclusion_text(sentences)
    violations = check_compliance(text)
    if violations:  # defensive: a template edit must never ship advice
        log.error("conclusion contained banned phrases: %s", violations)
        text = "Conclusion suppressed: generated text failed the compliance check."
    items = "".join(
        f"<li>{_esc(s.text)}<span class='ctx' style='color:#5a6472;font-size:11px'> "
        f"[{_esc(s.metric)}]</span></li>"
        for s in sentences
    )
    return [
        "<h2 id='conclusion' class='section'>Conclusion</h2>",
        "<div class='legend'>Assembled deterministically from the figures above. "
        "Each statement is tagged with the metric that produced it, and the text "
        "is descriptive only — it contains no recommendation and no forecast.</div>",
        f"<ul style='font-size:13px;line-height:1.6'>{items}</ul>",
        f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>",
    ]


def _render_sources(data: Mapping[str, Any]) -> list[str]:
    analysis = data.get("analysis") or {}
    signals = data.get("signals") or {}
    rows = [
        ("Holdings &amp; weights", _esc(analysis.get("holdings_source", "n/a")),
         _esc(analysis.get("holdings_as_of") or "as reported"),
         "Issuer holdings file where registered, else Yahoo top-10."),
        ("Prices &amp; total return", "Yahoo Finance (adjusted close)",
         _esc(data.get("price_as_of")),
         "Adj Close reinvests dividends; returns = pct change at the stated frequency."),
        ("Analyst price targets",
         _esc(", ".join(analysis.get("target_stats_used") or []) or "median/mean consensus"),
         _esc(data.get("price_as_of")),
         "Consensus of covering sell-side analysts, via Yahoo Finance / FMP."),
        ("Fundamentals", "Yahoo Finance key statistics / FMP", "latest reported fiscal period",
         "Point-in-time as of the latest filing; not real-time."),
        ("Dividends", "Yahoo Finance distributions", "trailing 12 months / latest declared",
         "Trailing summed from actual distributions; indicated = latest declared rate."),
        ("Institutional (13F)", _esc(signals.get("source", "n/a")), "latest reported quarter",
         "Quarterly filings, lagged roughly 45 days after quarter end."),
        ("Insider activity", _esc(signals.get("source", "n/a")), "trailing 6 months",
         "Aggregated SEC Form 4 filings; lagged by filing dates."),
        ("Beta / alpha / R²", "Computed",
         f"{_esc(data.get('frequency'))} returns over {_esc(data.get('window'))}",
         "OLS of fund excess return on benchmark excess return."),
        ("Weighted ratios", "Computed", "—",
         "P/E-type: weighted harmonic mean. Margins/ROE/ROA/yield: weighted mean."),
        ("Equity / assets", "Derived", "latest reported",
         "ROA ÷ ROE (algebraically E/A for a common period); n/a when ROE ≤ 0."),
        ("Signal composites", _esc(signals.get("source", "not fetched")), "see signal rows",
         "Renormalized weighted mean of available components (v3 methodology)."),
    ]
    body = "".join(
        f"<tr><td class='txt'>{name}</td><td class='txt'>{source}</td>"
        f"<td class='txt'>{as_of}</td><td class='txt'>{formula}</td></tr>"
        for name, source, as_of, formula in rows
    )
    caveats = [
        DISCLAIMER,
        BENCHMARK_FIT_CAVEAT,
        SCENARIO_CAVEAT,
        TECHNICAL_CAVEAT,
        SIGNALS_CAVEAT,
        PERFORMANCE_NOTE,
        "Analyst price targets are third-party opinion aggregated from covering "
        "sell-side analysts. Yahoo's upstream estimate aggregator has "
        "historically been Refinitiv/LSEG, though the vendor is not disclosed "
        "per-request and may change; FMP's grades feed includes its TipRanks "
        "partnership fields where present.",
        "Cross-currency comparison: each series is measured in its own listing "
        "currency. International holdings and benchmarks are therefore unhedged "
        "and affected by exchange-rate movement.",
    ]
    unanalyzed = analysis.get("unanalyzed_tail")
    if unanalyzed:
        caveats.append(
            f"{_pct(unanalyzed)} of the fund by weight lies outside the analyzed "
            "holdings and is excluded from every holdings-derived figure."
        )
    return [
        "<h2 id='sources' class='section'>Sources &amp; methodology</h2>",
        "<table class='prov'><thead><tr><th class='txt'>Metric family</th>"
        "<th class='txt'>Source</th><th class='txt'>As of</th>"
        f"<th class='txt'>Formula / note</th></tr></thead><tbody>{body}</tbody></table>",
        "<h3>Methodology</h3>",
        f"<div class='legend'>Return basis: total return (dividends reinvested). "
        f"Frequency: {_esc(data.get('frequency'))}, annualized by √periods "
        f"(daily 252, weekly 52, monthly 12); multi-year figures are geometric "
        f"(CAGR). Risk-free rate: {_pct(data.get('risk_free_annual'), 2)} annual. "
        "Series are inner-joined on common trading dates and never forward-filled. "
        "Aggregates are coverage-rescaled: missing inputs are excluded and "
        "disclosed, weights are never renormalized to 1, and the unanalyzed tail "
        "is stated.</div>",
        "<h3>Caveats</h3><ul style='font-size:12px;color:#5a6472'>"
        + "".join(f"<li>{_esc(c)}</li>" for c in caveats)
        + "</ul>",
    ]
