"""Research-report assembly — compute, then render (v4.1 reduced scope).

The report is now a **fund-vs-benchmark comparison plus holdings upside**:
performance and risk relative to auto-selected benchmarks, a fund-level
sensitivity/scenario view, and a slim holdings table of analyst upside.
Dividends, per-holding fundamentals (incl. ROE/ROA), technicals, signals,
per-holding beta, the correlation heatmap and the factor model were all
removed in v4.1 — from data fetching through to the conclusion.

Split in two pure halves (no network, no I/O either side):

* :func:`compute_report` — takes an already-fetched data bundle → every
  number the report shows.
* :func:`render_html` — that computed structure → one self-contained HTML
  document (inline CSS, base64 charts, zero external requests).
"""

from __future__ import annotations

import html
import logging
from typing import Any, Mapping, Sequence

import pandas as pd

from .. import analytics as an
from .. import format as fmt
from ..benchmarks import BENCHMARK_FIT_CAVEAT
from . import charts
from .narrative import build_conclusion, check_compliance, render_conclusion_text
from .templates import DISCLAIMER, PERFORMANCE_NOTE, REPORT_CSS

log = logging.getLogger(__name__)

SCENARIO_CAVEAT = (
    "This table is a first-order linear approximation (fund move = beta × "
    "index move). It ignores idiosyncratic risk, non-linearity, and changing "
    "correlations, and is not a forecast."
)

#: Sections in render order (v4.1: fundamentals/dividends/technicals/signals
#: removed).
SECTIONS = ("dashboard", "performance", "risk", "holdings", "conclusion", "glossary", "sources")


# --- formatting helpers -------------------------------------------------------


def _esc(value: Any) -> str:
    return html.escape(str(value)) if value is not None else ""


def _pct(value: float | None, places: int = 1, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100.0:{'+' if signed else ''}.{places}f}%"


def _num(value: float | None, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:,.{places}f}"


def _signed_cell(value: float | None, places: int = 1) -> str:
    if value is None:
        return '<td class="na">n/a</td>'
    css = "pos" if value >= 0 else "neg"
    return f'<td class="{css}">{value * 100.0:+.{places}f}%</td>'


# --- computation --------------------------------------------------------------


def compute_report(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Compute every figure in the report from a fetched data bundle.

    Bundle keys (v4.1): ``fund``, ``generated_at``, ``analysis`` (v1/v2
    result), ``fund_meta``, ``benchmarks`` (list of Benchmark), ``history``
    (symbol → history dict), ``benchmark_meta``, ``config``.
    """
    config = dict(bundle.get("config") or {})
    frequency = str(config.get("return_frequency", "weekly"))
    window = str(config.get("perf_window", "1Y"))
    risk_free = float(config.get("risk_free_annual", 0.04))
    var_horizon = int(config.get("var_horizon_days", 5))
    dpi = int(config.get("chart_dpi", charts.DEFAULT_DPI))

    fund = str(bundle["fund"])
    analysis = dict(bundle.get("analysis") or {})
    meta = dict(bundle.get("fund_meta") or {})
    benchmark_objects = list(bundle.get("benchmarks") or [])
    history = dict(bundle.get("history") or {})

    charts.reset_palette()
    from .. import data_quality as _dq

    result: dict[str, Any] = {
        "fund": fund,
        "fund_name": meta.get("name"),
        "data_quality": _dq.assess(
            analysis, resolution=bundle.get("benchmark_resolution"), meta=meta,
            turnover=bundle.get("turnover")).to_dict(),
        "generated_at": bundle.get("generated_at"),
        "window": window,
        "frequency": frequency,
        "risk_free_annual": risk_free,
        "meta": meta,
        "benchmarks": [
            {"symbol": b.symbol, "rationale": b.rationale, "role": b.role}
            for b in benchmark_objects
        ],
        "benchmark_resolution": bundle.get("benchmark_resolution"),
        "attribution": bundle.get("attribution"),
        "analysis": analysis,
        "warnings": list(analysis.get("warnings") or []),
        "charts": {},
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
    if primary and len(fund_window) > 1:
        aligned_fund, _bench = an.align(fund_window, an.window_slice(benchmark_prices[primary], window))
        if len(aligned_fund) < len(fund_window):
            result["window_truncated"] = {
                "requested": window,
                "start": str(aligned_fund.index[0])[:10] if len(aligned_fund) else None,
                "observations": len(aligned_fund),
            }

    # -- fund-level risk & sensitivity (no per-holding beta in v4.1) ---------
    fund_returns = an.to_returns(fund_prices, frequency)
    result["regressions"] = {}
    result["risk"] = {}
    result["scenarios"] = {}
    for symbol, prices in benchmark_prices.items():
        bench_returns = an.to_returns(prices, frequency)
        regression = an.regress(fund_returns, bench_returns, risk_free, frequency)
        result["regressions"][symbol] = regression
        result["risk"][symbol] = an.risk_stats(
            fund_prices, prices, risk_free, frequency, var_horizon
        )
        result["scenarios"][symbol] = an.scenario_table(regression.beta)

    # -- charts (7 in v4.1) --------------------------------------------------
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
    rows_ext = list(analysis.get("rows_ext") or [])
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
    # §4A: CIO-class visual analytics carried from the bundle + static renderings
    result["active"] = bundle.get("active")
    result["bubble_map"] = bundle.get("bubble_map")
    result["quality_matrix"] = bundle.get("quality_matrix")
    if result["active"] and (result["active"].get("sector_active")):
        av = result["active"]
        bsym = av.get("benchmark_symbol") or "benchmark"
        src = (f"Holdings: {fund} issuer file"
               + (f" ({av['fund_as_of']})" if av.get("fund_as_of") else "")
               + f"; {bsym} issuer file"
               + (f" ({av['benchmark_as_of']})" if av.get("benchmark_as_of") else ""))
        result["charts"]["active_sectors"] = charts.chart_active_sectors(
            result["active"]["sector_active"], dpi, source=src)
    if result["bubble_map"]:
        result["charts"]["bubble"] = charts.chart_bubble_map(result["bubble_map"], dpi)
    if result["quality_matrix"]:
        result["charts"]["matrix"] = charts.chart_quality_matrix(result["quality_matrix"], dpi)

    # -- turnover & weight-drift (§5): block carried from the bundle + charts --
    turnover = bundle.get("turnover")
    result["turnover"] = turnover
    if turnover:
        result["charts"]["turnover_time"] = charts.chart_turnover_over_time(
            turnover.get("intervals"), dpi)
        if turnover.get("latest"):
            result["charts"]["turnover_tornado"] = charts.chart_weight_change_tornado(
                turnover["latest"], dpi)
        wh = turnover.get("weight_history") or {}
        result["charts"]["weight_history"] = charts.chart_weight_history(
            wh.get("series"), wh.get("top"), dpi)

    # -- conclusion inputs (surviving metrics only) --------------------------
    one_year = next((r for r in result["returns"] if r["window"] == window), None) or {}
    regression = result["regressions"].get(primary) if primary else None
    risk = result["risk"].get(primary) if primary else None
    dispersions = [r.get("dispersion") for r in rows_ext if r.get("dispersion") is not None]
    average_dispersion = sum(dispersions) / len(dispersions) if dispersions else None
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
        "tracking_error": risk.tracking_error if risk else None,
        "effective_n": analysis.get("effective_n"),
        "blended_upside": analysis.get("blended_upside"),
        "coverage_of_analyzed": (
            analysis.get("coverage") / analysis.get("top_n_weight")
            if analysis.get("top_n_weight") else None
        ),
        "dispersion_label": (
            "wide" if average_dispersion and average_dispersion > 0.6
            else "moderate" if average_dispersion else "unreported"
        ),
        "unanalyzed_tail": analysis.get("unanalyzed_tail"),
    }
    # §4A.4 — active-share + expense conclusion inputs
    active = result.get("active") or {}
    if active:
        metrics.update({
            "active_share": active.get("active_share"),
            "active_share_read": active.get("active_share_read"),
            "active_benchmark": active.get("benchmark_symbol"),
            "fund_expense": active.get("fund_expense"),
            "benchmark_expense": active.get("benchmark_expense"),
        })
    result["conclusion_metrics"] = metrics
    result["conclusion"] = build_conclusion(metrics)
    # §5: append the deterministic turnover sentence when snapshot data exists.
    turnover_conclusion = (result.get("turnover") or {}).get("conclusion")
    if turnover_conclusion:
        from .narrative import Sentence
        result["conclusion"].append(Sentence("turnover", turnover_conclusion))

    # -- glossary (§10): auto-collected from the figures this report renders --
    from .. import glossary as _gl

    collector = _gl.TermCollector()
    _gl.register_fund_report_terms(collector, result)
    entries, missing = _gl.build_glossary(collector.terms)
    if missing:  # pragma: no cover - would be a drift bug (a marked term lacks a definition)
        log.warning("fund glossary drift: marked terms without definitions: %s", missing)
    result["glossary"] = [
        {"key": e.key, "term": e.term, "definition": e.definition} for e in entries
    ]
    return result


# --- rendering ----------------------------------------------------------------


def render_html(data: Mapping[str, Any], sections: Sequence[str] | None = None) -> str:
    """Render the computed report as one self-contained HTML document."""
    enabled = set(sections or SECTIONS)
    fund = _esc(data["fund"])
    parts: list[str] = [f"<style>{REPORT_CSS}</style><div class='page'>"]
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
        parts.extend(_render_attribution(data))
        parts.extend(_render_allocation_vs_benchmark(data))
        parts.extend(_render_costs(data))
        parts.extend(_render_turnover(data))
        parts.extend(_render_risk_return_map(data))
        parts.extend(_render_composite_matrix(data))
    if "conclusion" in enabled:
        parts.extend(_render_conclusion(data))
    if "glossary" in enabled:
        parts.extend(_render_glossary(data))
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
        f"<li><b>{_esc(b['symbol'])}</b> "
        f"<span class='ctx' style='color:#5a6472'>[{_esc(b.get('role', ''))}]</span> "
        f"— {_esc(b['rationale'])}</li>"
        for b in data.get("benchmarks") or []
    )
    return [
        f"<h1>{_esc(data['fund'])} — Fund Research Report</h1>",
        f"<div class='sub'>{_esc(name) if name else ''}</div>",
        f"<div class='sub'>{' · '.join(bits)}</div>",
        *_render_benchmark_rationale(data.get("benchmark_resolution")),
        f"<h3>Benchmarks used</h3><ul style='font-size:13px'>{rows}</ul>"
        f"<div class='caveat'>{_esc(BENCHMARK_FIT_CAVEAT)}</div>",
        f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>",
    ]


#: Human labels for the resolver flags (glossary shown next to a raised flag).
_FLAG_LABELS = {
    "UNRESOLVED": "no metadata resolved — total-market fallback (never large-cap)",
    "UNVALIDATED": "too little return history to validate empirically",
    "METADATA_CONFLICT": "fund returns track a different-region index than metadata implies",
    "AUTO_SWITCH": "benchmark switched empirically to the best-fitting candidate",
    "PROXY_GAP": "the proxy approximates the stated index (no exact single-ETF match)",
    "UNSUPPORTED_ASSET_CLASS": "bond/allocation mandate — equity relative metrics suppressed",
}


def _render_benchmark_rationale(resolution: Any) -> list[str]:
    """Benchmark-resolution disclosure: sources, choice, validation table, flags (§3)."""
    if not resolution:
        return [
            "<div class='caveat'>Benchmarks were supplied by configuration "
            "override; the four-layer resolver was not used.</div>"
        ]
    res = dict(resolution)
    region = res.get("region")
    tier = res.get("tier")
    style = res.get("style")
    cap = res.get("median_cap")
    cap_text = f" · holdings-weighted median cap {_fmt_cap(cap)}" if cap else ""
    # Index name vs ETF proxy stated explicitly (§2.1): an investor cannot buy an
    # index, only the proxy — so the report names both and labels which is which.
    primary_lbl = (f"<b>{_esc(res.get('primary_name'))}</b> — via {_esc(res.get('primary'))} "
                   "<span class='ctx'>(ETF proxy)</span>")
    # R² of the primary, pulled from the empirical-fit candidates for the both-shown line.
    prim_r2 = next((c.get("r_squared") for c in res.get("candidates") or []
                    if str(c.get("symbol", "")).upper() == str(res.get("primary", "")).upper()
                    and c.get("r_squared") is not None), None)
    parts = [
        "<h3>Benchmark rationale</h3>",
        "<div class='sub'>"
        f"Asset class <b>{_esc(res.get('asset_class', 'equity'))}</b> · "
        f"region <b>{_esc(region)}</b> <span class='ctx'>({_esc(res.get('region_source'))})</span> · "
        f"tier <b>{_esc(tier or '—')}</b> <span class='ctx'>({_esc(res.get('tier_source'))})</span> · "
        f"style <b>{_esc(style or '—')}</b> <span class='ctx'>({_esc(res.get('style_source'))})</span>"
        f"{_esc(cap_text)}.</div>",
        f"<div class='sub'>Primary {primary_lbl}"
        + (" · <b>empirically validated</b>" if res.get("validated") else "")
        + ".</div>",
    ]
    # Currency treatment (§2.2): stated for every fund; an international
    # comparison flags the hedged/unhedged basis as a possible mismatch.
    ct = res.get("currency_treatment")
    if ct:
        cur_line = f"Currency treatment: <b>{_esc(ct)}</b>."
        if res.get("currency_mismatch_possible"):
            cur_line += (" A currency-hedged fund compared with this unhedged proxy is a "
                         "basis mismatch — relative return and volatility are affected.")
        parts.append(f"<div class='sub'>{cur_line}</div>")
    # Stated (prospectus) benchmark — shown ALONGSIDE the empirical primary when
    # they differ, never silently replaced (§2.1).
    stated = res.get("stated")
    if stated and str(stated).upper() != str(res.get("primary", "")).upper():
        r2_txt = f" (R²={prim_r2:.2f})" if prim_r2 is not None else ""
        parts.append(
            "<div class='sub'>Stated (prospectus) benchmark: "
            f"<b>{_esc(res.get('stated_name') or stated)}</b> — via {_esc(stated)}. "
            f"Empirically closest: <b>{_esc(res.get('primary_name'))}</b> — via "
            f"{_esc(res.get('primary'))}{r2_txt}. Both are shown; the stated benchmark is "
            "not replaced.</div>")
    if res.get("secondary"):
        parts.append(
            f"<div class='sub'>Broad-market context: <b>{_esc(res.get('secondary_name'))}</b> "
            f"— via {_esc(res.get('secondary'))} <span class='ctx'>(context, not a "
            "like-for-like benchmark)</span>.</div>")
    # disclosures (auto-switch / conflict / proxy-gap / unresolved / unsupported)
    for line in res.get("disclosures") or []:
        cls = "warn" if any(f in line for f in ("CONFLICT", "UNRESOLVED", "UNSUPPORTED")) else "caveat"
        glyph = "⚠ " if cls == "warn" else "Note: "
        parts.append(f"<div class='{cls}'>{glyph}{_esc(line)}</div>")
    # flags glossary
    flags = [f for f in (res.get("flags") or []) if f in _FLAG_LABELS]
    if flags:
        chips = " ".join(
            f"<span class='pill' title='{_esc(_FLAG_LABELS[f])}'>{_esc(f)}</span>" for f in flags
        )
        parts.append(f"<div class='sub' style='margin-top:4px'>Flags: {chips}</div>")
    # Layer-3 empirical validation table (top 5 candidates by R²)
    parts.extend(_render_validation_table(res.get("candidates") or []))
    return parts


def _render_validation_row(c: dict) -> str:
    te = c.get("tracking_error")
    te_cell = f"{te * 100:.1f}%" if te is not None else "—"
    fit = "✓" if c.get("plausible") else "·"
    return (
        f"<tr><td>{_esc(c.get('symbol'))}</td><td>{_esc(c.get('index_name'))}</td>"
        f"<td style='text-align:right'>{c.get('r_squared'):.2f}</td>"
        f"<td style='text-align:right'>{te_cell}</td>"
        f"<td style='text-align:right'>{c.get('observations')}</td>"
        f"<td style='text-align:center'>{fit}</td></tr>"
    )


def _render_validation_table(candidates: list) -> list[str]:
    """Top-5 candidate R²/tracking-error table (the evidence the user can see)."""
    scored = [c for c in candidates if c.get("r_squared") is not None][:5]
    if not scored:
        return ["<div class='caveat'>Empirical validation unavailable "
                "(insufficient overlapping return history).</div>"]
    body = "".join(_render_validation_row(c) for c in scored)
    return [
        "<h3 style='margin-top:10px'>Empirical fit (fund vs candidate benchmarks)</h3>",
        "<table style='font-size:12px;border-collapse:collapse' class='validation'>"
        "<thead><tr><th>Proxy</th><th>Index</th><th>R²</th><th>Tracking error</th>"
        "<th>Obs</th><th>Region-fit</th></tr></thead>"
        f"<tbody>{body}</tbody></table>",
        "<div class='caveat'>R² and tracking error on weekly total returns over the "
        "longest common window; the primary is the like-for-like benchmark, validated "
        "here against the fund's own returns.</div>",
    ]


def _fmt_cap(cap: float | None) -> str:
    from ..benchmarks import _fmt_cap as _f

    return _f(cap)


def _render_toc(enabled: set[str]) -> list[str]:
    labels = {
        "dashboard": "Executive dashboard", "performance": "Performance",
        "risk": "Risk &amp; sensitivity", "holdings": "Holdings detail",
        "conclusion": "Conclusion", "glossary": "Glossary",
        "sources": "Sources &amp; methodology",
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
    metrics = data.get("conclusion_metrics") or {}
    window_row = next(
        (r for r in data.get("returns") or [] if r["window"] == data.get("window")), {}
    )
    cards = [
        _metric(_pct(analysis.get("blended_upside"), signed=True), "Weighted analyst upside",
                f"coverage {_pct(analysis.get('coverage'))} · {metrics.get('dispersion_label', 'n/a')} dispersion"),
        _metric(_num(regression.beta if regression else None),
                f"Beta vs {primary or 'n/a'}",
                f"R² {_num(regression.r_squared if regression else None)}"),
        _metric(_pct(regression.alpha_annual if regression else None, signed=True),
                "Annualized alpha", "historical residual"),
        _metric(_pct(window_row.get("fund"), signed=True), f"{data.get('window')} total return",
                f"{primary or 'benchmark'} {_pct((window_row.get('benchmarks') or {}).get(primary), signed=True)} · "
                f"active {_pct((window_row.get('active') or {}).get(primary), signed=True)}"),
        _metric(_pct(risk.volatility if risk else None), "Annualized volatility"),
        _metric(_pct(risk.max_drawdown if risk else None, signed=True), "Max drawdown",
                f"{_esc(risk.drawdown_peak) if risk else ''} → {_esc(risk.drawdown_trough) if risk else ''}"),
        _metric(_pct(risk.tracking_error if risk else None), f"Tracking error vs {primary or 'n/a'}"),
        _metric(_num(analysis.get("effective_n"), 1), "Effective holdings (N)",
                f"HHI {_num(analysis.get('hhi'), 4)}"),
    ]
    # §4A.1 — active share, expense pairing, and the fee-drag line as headline facts.
    # A degenerate/suppressed comparison shows a single honest card, not a 0.0%
    # active share or a fund-vs-itself expense pairing (§D1/§D4).
    active = data.get("active") or {}
    if active:
        bench = active.get("benchmark_symbol")
        fe = active.get("fund_expense")
        if active.get("suppressed"):
            reason = active.get("suppression_reason")
            ctx = ("fund is its own benchmark" if reason == "degenerate"
                   else "benchmark comparison not available")
            cards.append(_metric("n/a", "Active share", ctx))
            cards.append(_metric(_pct(fe, 2), "Expense ratio",
                                 "relative-cost comparison not applicable"))
        else:
            if active.get("active_share") is None:
                cards.append(_metric("n/a", f"Active share vs {bench}",
                                     "partial benchmark coverage — suppressed"))
            else:
                cards.append(_metric(_pct(active.get("active_share")), f"Active share vs {bench}",
                                     _esc(active.get("active_share_read"))))
            be = active.get("benchmark_expense")
            drag = active.get("fee_drag") or {}
            cards.append(_metric(
                f"{_pct(fe, 2)} vs {_pct(be, 2)}", f"Expense ratio vs {bench}",
                (f"fee difference ≈ ${drag['cumulative_cost']:,.0f} over {drag['years']}y (illustration)"
                 if drag else "expense ratio unavailable")))
    warnings = "".join(f"<div class='warn'>⚠ {_esc(w)}</div>" for w in data.get("warnings") or [])
    # §5: one turnover line in the dashboard (reported ratio + latest active).
    turnover_line = ""
    turnover = data.get("turnover") or {}
    if turnover.get("dashboard_line"):
        turnover_line = f"<div class='dashline'>Turnover — {_esc(turnover['dashboard_line'])}</div>"
    dq = (data.get("data_quality") or {}).get("line")
    dq_line = (f"<div class='dataquality'>ⓘ {_esc(dq)}</div>") if dq else ""
    return [
        "<h2 id='dashboard' class='section'>Executive dashboard</h2>",
        dq_line,
        f"<div class='grid'>{''.join(cards)}</div>",
        turnover_line,
        warnings,
        f"<div class='caveat'>{_esc(PERFORMANCE_NOTE)}</div>",
    ]


def _render_turnover(data: Mapping[str, Any]) -> list[str]:
    """"Holdings changes & turnover" (§5) — after Allocation vs benchmark."""
    t = data.get("turnover")
    if not t:
        return []
    out = ["<h2 id='turnover' class='section'>Holdings changes &amp; turnover</h2>"]
    # Tier 1 — reported ratio (always the headline), dated to its fiscal period
    # (the figure is annual/fiscal, so it is always dated — §4).
    from ..turnover import reported_asof_note

    as_of = ""
    if t.get("reported_ratio") is not None:
        as_of = f" ({_esc(reported_asof_note(t.get('reported_as_of')))})"
    out.append(f"<p><b>Reported annual turnover:</b> {_esc(t.get('reported_read'))}{as_of}.</p>")
    if t.get("reported_suspect"):
        out.append("<p class='caveat'>The source's reported-turnover value failed a "
                   "plausibility check and is not shown; see the confidence line.</p>")

    if t.get("tier") == "snapshot-derived" and t.get("latest"):
        latest = t["latest"]
        out.append(f"<p class='sub'>Interval: {_esc(latest.get('interval_label'))} · "
                   f"{_esc(latest.get('depth_note'))}</p>")
        atv = latest.get("active_turnover_annualized") if latest.get("annualized") else latest.get("active_turnover")
        out.append("<div class='grid'>")
        out.append(_metric(_pct(atv), "Active turnover (annualized)", "manager trading, beyond price"))
        out.append(_metric(_pct(latest.get("passive_drift")), "Passive drift", "market movement alone"))
        out.append(_metric(_num(latest.get("stability"), 2), "Weight persisted",
                           "share of prior weight still held"))
        out.append(_metric(f"{len(latest.get('entries') or [])} / {len(latest.get('exits') or [])}",
                           "Entries / exits",
                           f"+{_pct(latest.get('entry_weight'))} / −{_pct(latest.get('exit_weight'))}"))
        out.append(_metric(_signed_int(latest.get("holdings_count_change")), "Holdings count change"))
        out.append(_metric(_tsigned_num(latest.get("effn_change"), 1), "Effective-N change",
                           f"HHI {_tsigned_num(latest.get('hhi_change'), 4)}"))
        out.append("</div>")
        if latest.get("unattributable_weight"):
            out.append(f"<p class='caveat'>Unattributable: {_pct(latest.get('unattributable_weight'))} "
                       "of prior weight lacked interval price data and was excluded from the "
                       "active/passive split (not counted as trading).</p>")
        out.append(_chart(data, "turnover_time", "Turnover over time"))
        out.append(_chart(data, "turnover_tornado", "Largest active weight changes"))
        out.append(_chart(data, "weight_history", "Top-holdings weight history"))
        out += _render_top_moves(latest)
    else:
        out.append(f"<p class='sub'>{_esc(t.get('insufficient_state'))}</p>")

    out.append(f"<div class='caveat'>{_esc(t.get('methodology'))}</div>")
    return out


def _render_top_moves(latest: Mapping[str, Any]) -> list[str]:
    ups, downs = latest.get("top_increases") or [], latest.get("top_decreases") or []
    if not ups and not downs:
        return []
    def _rows(moves):
        return "".join(
            f"<tr data-symbol='{_esc(m['symbol'])}' class='clickable'><td>{_esc(m['symbol'])}</td>"
            f"<td class='num'>{_signed(m['active'])}</td></tr>" for m in moves)
    return [
        "<div class='split'>",
        f"<table><thead><tr><th>Largest increases</th><th>Active Δ</th></tr></thead><tbody>{_rows(ups)}</tbody></table>",
        f"<table><thead><tr><th>Largest decreases</th><th>Active Δ</th></tr></thead><tbody>{_rows(downs)}</tbody></table>",
        "</div>",
    ]


def _signed_int(v: Any) -> str:
    return "n/a" if v is None else f"{v:+d}"


def _tsigned_num(v: Any, places: int = 1) -> str:
    """Signed plain number (not a percent) — for effN/HHI deltas."""
    return "n/a" if v is None else f"{v:+.{places}f}"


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
        "Series in other currencies are measured unhedged in their own "
        "currency; cross-currency comparisons are affected by exchange rates.",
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
    return parts


def _render_holdings(data: Mapping[str, Any]) -> list[str]:
    analysis = data.get("analysis") or {}
    rows_ext = list(analysis.get("rows_ext") or [])
    body = []
    for row in rows_ext:
        flags = ""
        for flag, glyph in (("suspect", "!"), ("few-analysts", "†"), ("wide-dispersion", "~")):
            if flag in (row.get("flags") or []):
                flags += glyph
        low, high = row.get("target_low"), row.get("target_high")
        dispersion = f"{_num(low)}–{_num(high)}" if low is not None and high is not None else "n/a"
        source = row.get("target_stat") or "n/a"
        body.append(
            "<tr>"
            f"<td class='txt'>{_esc(row.get('symbol'))}{flags}</td>"
            f"<td class='txt'>{_esc(row.get('name') or '—')}</td>"
            f"<td class='txt'>{_esc(fmt.display_sector(row.get('sector')) if row.get('sector') else '—')}</td>"
            f"<td>{_pct(row.get('weight'), 2)}</td>"
            f"{_signed_cell(row.get('contribution'))}"      # v7: realized contribution
            f"<td>{_num(row.get('price'))}</td>"
            f"<td>{_num(row.get('target'))}</td>"
            f"{_signed_cell(row.get('upside'))}"
            f"<td>{_esc(dispersion)}</td>"
            f"<td>{_num(row.get('n_analysts'), 0)}</td>"
            f"<td class='txt'>{_esc(source)}</td>"
            "</tr>"
        )
    attr_window = ((data.get("attribution") or {}).get("window")) or "window"
    groups = (
        "<tr><th class='group' colspan='4'>Identity</th>"
        "<th class='group' colspan='1'>Realized</th>"
        "<th class='group' colspan='6'>Analyst upside (forward)</th></tr>"
    )
    header = (
        "<tr><th class='txt'>Symbol</th><th class='txt'>Name</th>"
        "<th class='txt'>Sector</th><th>Weight</th>"
        f"<th>Contribution ({_esc(attr_window)})</th>"
        "<th>Price</th><th>Target</th><th>Upside</th><th>Dispersion (low–high)</th>"
        "<th>Analysts</th><th class='txt'>Target source</th></tr>"
    )
    return [
        "<h2 id='holdings' class='section'>Holdings detail</h2>",
        "<div class='legend'>Sorted by weight. Every cell is n/a-safe; an "
        "absent figure means the data was unavailable, never zero. Upside, "
        "dispersion and target are third-party analyst opinion, not "
        "guarantees.</div>",
        f"<table><thead>{groups}{header}</thead><tbody>{''.join(body)}</tbody></table>",
        "<div class='legend'>Flags: <b>!</b> suspect target/price ratio (excluded "
        "from the blend) · <b>†</b> fewer than three analysts · <b>~</b> wide "
        "analyst dispersion between the low and high target.</div>",
        _chart(data, "upside", "Per-holding upside"),
        _chart(data, "sectors", "Sector allocation vs benchmark"),
    ]


def _render_attribution(data: Mapping[str, Any]) -> list[str]:
    """Return-attribution panel (§6): top contributors/detractors + caveat."""
    att = data.get("attribution")
    if not att or not (att.get("top_contributors") or att.get("top_detractors")):
        return []

    def _rows(items):
        return "".join(
            f"<tr><td class='txt'>{_esc(c.get('symbol'))}</td>"
            f"{_signed_cell(c.get('contribution'))}"
            f"{_signed_cell(c.get('window_return'))}"
            f"{_signed_cell(c.get('upside'))}</tr>"
            for c in items
        )

    header = ("<tr><th class='txt'>Symbol</th><th>Contribution</th>"
              "<th>Return</th><th>Upside (fwd)</th></tr>")
    win = _esc(att.get("window"))
    fund_ret = att.get("fund_window_return")
    return [
        "<h2 class='section'>Return attribution</h2>",
        f"<div class='sub'>Fund return over {win}: {_signed(fund_ret)}. Backward "
        "contribution shown beside forward analyst upside — neither is advice.</div>",
        f"<h3 style='font-size:14px'>{_esc(_cap(att.get('contributor_label')))}</h3>",
        f"<table><thead>{header}</thead><tbody>{_rows(att.get('top_contributors') or [])}</tbody></table>",
        f"<h3 style='font-size:14px'>{_esc(_cap(att.get('detractor_label')))}</h3>",
        f"<table><thead>{header}</thead><tbody>{_rows(att.get('top_detractors') or [])}</tbody></table>",
        f"<div class='caveat'>{_esc(att.get('caveat'))}</div>",
    ]


def _signed(v):
    return "n/a" if v is None else f"{v * 100:+.1f}%"


def _cap(s):
    return s[:1].upper() + s[1:] if s else s


# --- §4A CIO-class sections --------------------------------------------------


def _active_rows(items) -> str:
    return "".join(
        f"<tr><td class='txt'>{_esc(w.get('symbol'))}</td>"
        f"<td class='txt'>{_esc(w.get('sector') or '—')}</td>"
        f"<td>{_pct(w.get('w_fund'), 2)}</td><td>{_pct(w.get('w_benchmark'), 2)}</td>"
        f"{_signed_cell(w.get('active_weight'), 2)}</tr>"
        for w in items
    )


def _asof(value: Any) -> str:
    """As-of date, or an honest 'not disclosed' — never a bare 'n/a' (§D8)."""
    return _esc(value) if value else "not disclosed by source"


def _render_allocation_vs_benchmark(data: Mapping[str, Any]) -> list[str]:
    """§4A.2 — active share, sector over/underweights, top over/underweight tables.

    A degenerate / all-zero / missing-data comparison is replaced by one honest
    line rather than a wall of zeros (§1.2) — the ``suppressed`` flag and its
    ``note`` come from the shared viability gate.
    """
    active = data.get("active")
    if not active:
        return []
    bench = _esc(active.get("benchmark_symbol"))
    if active.get("suppressed"):
        note = active.get("note") or (
            "Allocation-vs-benchmark comparison is not applicable for this fund.")
        return ["<h2 class='section'>Allocation vs benchmark</h2>",
                f"<div class='sub'>{_esc(note)}</div>"]

    share = active.get("active_share")
    share_txt = (f"<b>{_pct(share)}</b> — {_esc(active.get('active_share_read'))}"
                 if share is not None else "<b>n/a</b> (suppressed — partial benchmark coverage)")
    hdr = ("<tr><th class='txt'>Symbol</th><th class='txt'>Sector</th>"
           "<th>Fund</th><th>Benchmark</th><th>Active</th></tr>")
    parts = [
        "<h2 class='section'>Allocation vs benchmark</h2>",
        f"<div class='sub'>Active share versus {bench}: {share_txt}. "
        "0% = identical to the benchmark, 100% = no overlap. Active weights are "
        "shown, not proposed.</div>",
        f"<div class='sub'>Holdings as of: fund {_asof(active.get('fund_as_of'))} · "
        f"{bench} {_asof(active.get('benchmark_as_of'))}.</div>",
        _chart(data, "active_sectors", "Sector allocation vs benchmark"),
    ]
    # Over/underweight tables are disjoint by construction and each is shown only
    # when it has rows — an empty side is dropped, never rendered as a header
    # over an empty body (§D2).
    over = active.get("overweights") or []
    under = active.get("underweights") or []
    if over:
        parts += ["<h3 style='font-size:14px'>Top overweights</h3>",
                  f"<table><thead>{hdr}</thead><tbody>{_active_rows(over)}</tbody></table>"]
    if under:
        parts += ["<h3 style='font-size:14px'>Top underweights</h3>",
                  f"<table><thead>{hdr}</thead><tbody>{_active_rows(under)}</tbody></table>"]
    if not over and not under:
        parts.append("<div class='sub'>No material over- or underweights versus the "
                     "benchmark on the analyzed holdings.</div>")
    for c in active.get("caveats") or []:
        parts.append(f"<div class='caveat'>{_esc(c)}</div>")
    return parts


def _render_costs(data: Mapping[str, Any]) -> list[str]:
    """§4A.2 — expense ratios + fee-drag illustration + the one factual sentence.

    Suppressed when the comparison is degenerate: a fund-vs-itself fee table
    (the same 0.18% twice, $0 drag) is meaningless (§D4)."""
    active = data.get("active")
    if not active:
        return []
    if active.get("suppressed"):
        # Show the fund's own fee as a fact, but no relative comparison / drag.
        fe = active.get("fund_expense")
        line = (f"Expense ratio: {_pct(fe, 2)}." if fe is not None
                else "Expense ratio not disclosed by source.")
        return ["<h2 class='section'>Costs</h2>",
                f"<div class='sub'>{line} A relative-cost comparison is not applicable "
                "(no distinct benchmark for this fund).</div>"]

    bench = _esc(active.get("benchmark_symbol"))
    fe, be = active.get("fund_expense"), active.get("benchmark_expense")
    drag = active.get("fee_drag")
    parts = [
        "<h2 class='section'>Costs</h2>",
        "<table><thead><tr><th class='txt'></th><th>Expense ratio</th></tr></thead><tbody>"
        f"<tr><td class='txt'>{_esc(active.get('fund'))}</td><td>{_pct(fe, 2)}</td></tr>"
        f"<tr><td class='txt'>{bench}</td><td>{_pct(be, 2)}</td></tr></tbody></table>",
    ]
    if drag:
        parts.append(f"<div class='sub'>{_esc(drag.get('illustration_note'))}</div>")
    else:
        parts.append("<div class='caveat'>Expense ratio not disclosed by source for one or "
                     "both funds — fee-drag illustration omitted.</div>")
    parts.append("<div class='sub'>The fee difference is a certain, compounding cost; most "
                 "other figures in this report are estimates.</div>")
    return parts


def _render_risk_return_map(data: Mapping[str, Any]) -> list[str]:
    """§4A.2 — the bubble map's static rendering (top-N + grey tail)."""
    bubble = data.get("bubble_map")
    if not bubble:
        return []
    parts = [
        "<h2 class='section'>Holdings: risk &amp; return map</h2>",
        _chart(data, "bubble", "Holdings: risk & return map"),
        f"<div class='caveat'>{_esc(bubble.get('caveat'))}</div>",
    ]
    for c in bubble.get("caveats") or []:
        parts.append(f"<div class='sub'>{_esc(c)}</div>")
    return parts


def _render_composite_matrix(data: Mapping[str, Any]) -> list[str]:
    """§4A.2 — quality/risk matrix, only when the composite is available."""
    matrix = data.get("quality_matrix")
    if not matrix:
        return []
    if not matrix.get("available"):
        return ["<h2 class='section'>Holdings: composite vs risk</h2>",
                f"<div class='sub'>Not shown — {_esc(matrix.get('reason'))}.</div>"]
    parts = [
        "<h2 class='section'>Holdings: composite vs risk</h2>",
        _chart(data, "matrix", "Holdings: composite vs risk"),
        f"<div class='caveat'>{_esc(matrix.get('caveat'))}</div>",
    ]
    for c in matrix.get("caveats") or []:
        parts.append(f"<div class='sub'>{_esc(c)}</div>")
    return parts


def _render_glossary(data: Mapping[str, Any]) -> list[str]:
    """Plain-language definitions of the metrics this report shows (§10).

    Auto-collected in :func:`compute_report`, so it lists exactly the terms the
    report renders — nothing more, nothing less. ``data-term`` on each entry
    lets the two-way-sync test pair markers with definitions."""
    entries = data.get("glossary") or []
    if not entries:
        return []
    out = [
        "<h2 id='glossary' class='section'>Glossary</h2>",
        "<div class='legend'>Plain-language definitions of every metric this "
        "report shows — descriptive only, in the order a general reader meets them.</div>",
        "<dl class='glossary'>",
    ]
    for e in entries:
        out.append(
            f"<dt data-term='{_esc(e['key'])}'>{_esc(e['term'])}</dt>"
            f"<dd>{_esc(e['definition'])}</dd>"
        )
    out.append("</dl>")
    return out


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
        ("Beta / alpha / R²", "Computed",
         f"{_esc(data.get('frequency'))} returns over {_esc(data.get('window'))}",
         "OLS of fund excess return on benchmark excess return."),
        ("Risk suite", "Computed",
         f"{_esc(data.get('frequency'))} returns over {_esc(data.get('window'))}",
         "Volatility √-annualized; Sharpe/Sortino vs Rf; tracking error &amp; "
         "info ratio on active returns; VaR parametric &amp; historical."),
        ("Index sensitivity", "Computed", "—",
         "Fund move = beta × index move; first-order linear approximation, not a forecast."),
    ]
    # §4A.3 — provenance for the CIO-class metric families (recomputable in-doc)
    active = data.get("active")
    if active:
        bench = _esc(active.get("benchmark_symbol"))
        rows.append(("Active weights vs benchmark",
                     f"Fund holdings vs {bench} issuer holdings",
                     f"fund {_esc(active.get('fund_as_of') or 'n/a')} / {bench} {_esc(active.get('benchmark_as_of') or 'n/a')}",
                     "active weight = w_fund − w_benchmark, per holding and per sector."))
        rows.append(("Active share", "Computed", "—",
                     "Σ|w_fund − w_benchmark| / 2 over the union of holdings (0 = identical, 1 = no overlap)."))
        rows.append(("Expense ratios", "Fund meta (issuer / Yahoo / FMP)",
                     "as reported", "Annual expense ratio; shown for the fund and the benchmark ETF."))
        if active.get("fee_drag"):
            fd = active["fee_drag"]
            rows.append(("Fee-drag illustration", "Computed", "—",
                         f"principal·(1−exp_bench)^{fd['years']} − principal·(1−exp_fund)^{fd['years']}; "
                         "isolates the fee difference, equal gross returns assumed."))
    if data.get("bubble_map"):
        bm = data["bubble_map"]
        rows.append(("Risk/return map", "Computed", f"{_esc(bm.get('window'))} · {_esc(bm.get('frequency'))}",
                     "x = annualized volatility, y = window total return (or analyst upside), "
                     "size = weight, colour = correlation to the fund."))
    if (data.get("quality_matrix") or {}).get("available"):
        rows.append(("Composite vs risk", "Computed (v3 composite)", "—",
                     "y = v3 composite percentile (reconstructable from its shown components); "
                     "x = volatility or beta; gridlines at the medians."))
    turnover = data.get("turnover")
    if turnover:
        from ..turnover import reported_asof_note
        t_as_of = (reported_asof_note(turnover.get("reported_as_of"))
                   if turnover.get("reported_ratio") is not None else "—")
        rows.append(("Reported turnover", "Fund meta (Yahoo)", _esc(t_as_of),
                     "The lesser of total purchases or total sales over the fiscal year ÷ average "
                     "monthly net assets (the 'lesser of' strips out investor flows). Stored as a "
                     "fraction; a value implausibly large to be a fraction is recovered by one ÷100, "
                     "and a value still impossible after that is suppressed (plausibility guard)."))
    body = "".join(
        f"<tr><td class='txt'>{name}</td><td class='txt'>{source}</td>"
        f"<td class='txt'>{as_of}</td><td class='txt'>{formula}</td></tr>"
        for name, source, as_of, formula in rows
    )
    caveats = [
        DISCLAIMER,
        BENCHMARK_FIT_CAVEAT,
        SCENARIO_CAVEAT,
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


def write_csv_from_result(data: Mapping[str, Any], path: str) -> None:
    """Companion CSV of the slimmed holdings table (§14.7).

    Raw values, not display strings — identity + analyst upside only, matching
    the reduced holdings table.
    """
    import csv

    from ..security import sanitize_csv_row

    columns = [
        "symbol", "name", "sector", "weight", "price", "target", "upside",
        "target_low", "target_high", "n_analysts", "target_source", "flags",
    ]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in (data.get("analysis") or {}).get("rows_ext") or []:
            # Every cell through the CSV-injection guard (T5).
            writer.writerow(sanitize_csv_row([
                row.get("symbol"), row.get("name"), row.get("sector"),
                row.get("weight"), row.get("price"), row.get("target"),
                row.get("upside"), row.get("target_low"), row.get("target_high"),
                row.get("n_analysts"), row.get("target_stat"),
                "|".join(row.get("flags") or []),
            ]))
