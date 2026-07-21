"""Self-contained HTML portfolio report (§10) — tables + matplotlib charts.

Consumes the serializable result from :mod:`fund_analyzer.portfolio_engine` and
renders an offline HTML document: positions, statistics, the efficient frontier
(with the resampled cloud, CML, and named portfolios), the SML, the correlation
heatmap, the look-through panel, full methodology/provenance, and every mandated
caveat. Charts are deterministic base64 PNGs (reusing the report chart plumbing);
nothing is fetched at render time. Chart quantities are annualized for display;
all underlying math ran at the native frequency.
"""

from __future__ import annotations

import html
import math
from typing import Any

import numpy as np

from .report import charts as _charts


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _pct(v: Any, places: int = 1, signed: bool = False) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "n/a"
    return f"{v * 100:{'+' if signed else ''}.{places}f}%"


def _num(v: Any, places: int = 2) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "n/a"
    return f"{v:.{places}f}"


# --- charts -----------------------------------------------------------------


def _annualizer(result: dict) -> tuple[float, float]:
    ppy = float((result.get("whatif_inputs") or {}).get("periods_per_year", 52.0))
    return ppy, math.sqrt(ppy)


def frontier_chart(result: dict) -> str:
    ppy, sq = _annualizer(result)
    fig, ax = _charts._new_figure(8.6, 5.0)

    # resampled cloud (faint, behind everything)
    cloud = result.get("resampled_cloud")
    if cloud and cloud.get("enabled"):
        for fr in cloud["frontiers"]:
            xs = [p["std"] * sq for p in fr]
            ys = [p["mean"] * ppy for p in fr]
            ax.plot(xs, ys, color="#9ec5ff", alpha=0.10, linewidth=0.8, zorder=1)

    pts = result["frontier"]["points"]
    ax.plot([p["std"] * sq for p in pts], [p["mean"] * ppy for p in pts],
            color="#1f6feb", linewidth=2.0, label="Efficient frontier (no shorts)", zorder=3)

    cml = result.get("cml") or []
    if cml:
        ax.plot([p["std"] * sq for p in cml], [p["mean"] * ppy for p in cml],
                color="#3fb37f", linestyle="--", linewidth=1.3, label="Capital Market Line", zorder=2)

    named = result["named_portfolios"]
    for key, color, marker, label in [
        ("mvp", "#4c8dff", "o", "Min-variance"), ("tangency", "#e0a13c", "*", "Tangency"),
        ("current", "#e5687a", "s", "Current"), ("equal_weight", "#8a96a4", "^", "Equal weight"),
    ]:
        p = named.get(key)
        if p:
            ax.scatter([p["std"] * sq], [p["mean"] * ppy], c=color, marker=marker,
                       s=90 if marker == "*" else 55, edgecolors="white", linewidths=0.8,
                       zorder=5, label=label)

    ax.set_xlabel("Volatility σ (annualized)")
    ax.set_ylabel("Expected return μ (annualized)")
    ax.set_title("Efficient frontier — historical sample estimates")
    ax.legend(fontsize=8, loc="best")
    ax.grid(True, alpha=0.2)
    return _charts._to_base64(fig)


def sml_chart(result: dict) -> str:
    sml = result.get("sml")
    if not sml or not sml.get("assets"):
        return _charts.placeholder("Security Market Line", "no market-proxy betas available")
    fig, ax = _charts._new_figure(8.6, 4.6)
    betas = [a["beta"] for a in sml["assets"]]
    rf = sml["rf_annual"]
    mu_m = sml["market_mean_annual"]
    xs = np.linspace(0, max(betas + [1.2]) * 1.1, 50)
    ax.plot(xs, rf + (mu_m - rf) * xs, color="#1f6feb", linewidth=1.6,
            label="SML: rF + (μM − rF)·β")
    for a in sml["assets"]:
        ax.scatter([a["beta"]], [a["mean_annual"]], c="#e5687a", s=42, zorder=4)
        ax.annotate(a["ticker"], (a["beta"], a["mean_annual"]), fontsize=7,
                    xytext=(3, 3), textcoords="offset points")
    port = sml.get("portfolio") or {}
    if port.get("beta") is not None:
        ax.scatter([port["beta"]], [port["mean_annual"]], c="#e0a13c", marker="*", s=120,
                   edgecolors="white", zorder=5, label="Portfolio")
    ax.axhline(rf, color="#8a96a4", linestyle=":", linewidth=0.9)
    ax.set_xlabel("Beta (vs " + _esc(sml["market_proxy"]) + ")")
    ax.set_ylabel("Historical mean return (annualized)")
    ax.set_title("Security Market Line (CAPM) — vertical gap = α")
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.2)
    return _charts._to_base64(fig)


def heatmap_chart(result: dict) -> str:
    corr = result.get("correlation") or {}
    tickers = corr.get("tickers") or []
    matrix = np.array(corr.get("matrix") or [[]])
    if matrix.size == 0:
        return _charts.placeholder("Correlation", "no correlation matrix")
    fig, ax = _charts._new_figure(5.6, 5.0)
    im = ax.imshow(matrix, cmap="RdBu_r", vmin=-1, vmax=1)
    ax.set_xticks(range(len(tickers)))
    ax.set_yticks(range(len(tickers)))
    ax.set_xticklabels(tickers, rotation=45, ha="right", fontsize=7)
    ax.set_yticklabels(tickers, fontsize=7)
    for i in range(len(tickers)):
        for j in range(len(tickers)):
            ax.text(j, i, f"{matrix[i, j]:.2f}", ha="center", va="center", fontsize=6,
                    color="white" if abs(matrix[i, j]) > 0.6 else "black")
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    ax.set_title("Return correlation")
    return _charts._to_base64(fig)


# --- HTML assembly ----------------------------------------------------------

_CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1c2530;
max-width:920px;margin:24px auto;padding:0 16px;line-height:1.5}
h1{font-size:24px;margin-bottom:2px}h2{font-size:18px;margin-top:28px;border-bottom:1px solid #dde3ea;padding-bottom:4px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th,td{padding:5px 8px;border-bottom:1px solid #eef1f5;text-align:right}th:first-child,td:first-child{text-align:left}
thead th{background:#f7f9fc;border-bottom:1px solid #dde3ea}
.pos{color:#1a7f4b}.neg{color:#c0364b}.sub{color:#566372;font-size:13px}
.caveat{background:#fff8e6;border-left:3px solid #e0a13c;padding:8px 12px;margin:10px 0;font-size:13px}
.disclaimer{color:#8a96a4;font-size:12px;font-style:italic;margin-top:6px}
img{max-width:100%;margin:8px 0}
.metric{display:inline-block;margin:0 18px 8px 0}.metric b{font-size:20px;display:block}
.metric span{color:#566372;font-size:12px}
"""


def render_html(result: dict) -> str:
    if not result.get("ok"):
        return (f"<!doctype html><meta charset='utf-8'><style>{_CSS}</style>"
                f"<h1>Portfolio analysis</h1><div class='caveat'>Could not analyze: "
                f"{_esc(result.get('error'))}</div>")
    prov = result["provenance"]
    port = result["portfolio"]
    parts: list[str] = [
        "<!doctype html><meta charset='utf-8'><title>Portfolio Analysis</title>",
        f"<style>{_CSS}</style>",
        "<h1>Portfolio Analysis</h1>",
        f"<div class='sub'>Window {_esc(prov['window'])} · {_esc(prov['frequency'])} returns · "
        f"{prov['observations']} obs ({_esc(prov['window_start'])} → {_esc(prov['window_end'])}) · "
        f"market proxy {_esc(prov['market_proxy'])} · rF {_pct(prov['rf_annual'])}</div>",
        f"<div class='caveat'>{_esc(result['compliance']['portfolio'])}</div>",
    ]

    # headline metrics
    parts.append("<h2>Portfolio (as held)</h2><div>")
    for label, val in [
        ("Return (ann.)", _pct(port["mean_annual"])), ("Volatility (ann.)", _pct(port["std_annual"])),
        ("Sharpe", _num(port["sharpe"])), ("Beta", _num(port["beta"])),
        ("Effective N", _num(port["effective_n"], 1)),
    ]:
        parts.append(f"<div class='metric'><b>{val}</b><span>{label}</span></div>")
    parts.append("</div>")

    # per-asset table
    parts.append("<h2>Holdings</h2><table><thead><tr>"
                 "<th>Ticker</th><th>Weight</th><th>μ (ann.)</th><th>± SE</th>"
                 "<th>σ (ann.)</th><th>β</th><th>Sharpe</th></tr></thead><tbody>")
    for a in result["assets"]:
        parts.append(
            f"<tr><td>{_esc(a['ticker'])}</td><td>{_pct(a['weight'])}</td>"
            f"<td>{_pct(a['mean_annual'], signed=True)}</td><td class='sub'>±{_pct(a['se_annual'])}</td>"
            f"<td>{_pct(a['sigma_annual'])}</td><td>{_num(a['beta'])}</td><td>{_num(a['sharpe'])}</td></tr>")
    parts.append("</tbody></table>")
    if prov.get("dropped_assets"):
        parts.append(f"<div class='sub'>Dropped (short history): {_esc(', '.join(prov['dropped_assets'] and [d.get('ticker', d) if isinstance(d, dict) else d for d in prov['dropped_assets']]))}</div>")
    parts.append(f"<div class='sub'>Shrinkage intensity {_num(prov['shrinkage_intensity'])} "
                 f"({_esc(prov['shrinkage_target'])}); covariance condition number "
                 f"{_num(prov['condition_number'], 1)}. Means are noisy sample estimates (SE shown).</div>")

    # frontier
    parts.append("<h2>Efficient frontier</h2>")
    parts.append(f"<img src='data:image/png;base64,{frontier_chart(result)}' alt='frontier'>")
    parts.append("<div class='sub'>Inputs are sample estimates; the frontier is a property of the "
                 "historical sample, not of the future. The faint lines are bootstrap-resampled "
                 "frontiers — the spread is the estimation instability.</div>")

    # named portfolios
    parts.append("<h2>Named portfolios</h2><table><thead><tr><th>Portfolio</th>"
                 "<th>Return</th><th>Volatility</th><th>Sharpe</th></tr></thead><tbody>")
    ppy, sq = _annualizer(result)
    for key, label in [("current", "Current"), ("mvp", "Minimum-variance"),
                       ("tangency", "Tangency (max-Sharpe)"), ("equal_weight", "Equal weight")]:
        p = result["named_portfolios"].get(key) or {}
        parts.append(f"<tr><td>{label}</td><td>{_pct(p.get('mean', 0) * ppy)}</td>"
                     f"<td>{_pct(p.get('std', 0) * sq)}</td><td>{_num(p.get('sharpe'))}</td></tr>")
    parts.append("</tbody></table>")
    parts.append(f"<div class='caveat'>{_esc(result['compliance']['tangency_caveat'])}</div>")
    gap = result["efficiency_gap"]
    if gap.get("line"):
        parts.append(f"<div class='sub'>{_esc(gap['line'])}</div>")

    # SML + correlation
    parts.append("<h2>Security Market Line (CAPM)</h2>")
    parts.append(f"<img src='data:image/png;base64,{sml_chart(result)}' alt='sml'>")
    if result.get("sml"):
        parts.append(f"<div class='sub'>{_esc(result['sml']['caveat'])}</div>")
    parts.append("<h2>Correlation</h2>")
    parts.append(f"<img src='data:image/png;base64,{heatmap_chart(result)}' alt='corr'>")

    # look-through
    lt = result.get("look_through")
    if lt:
        parts.append("<h2>Fund look-through — what you actually own</h2>")
        parts.append(f"<div class='sub'>Line-item effective N {_num(lt['line_item_effective_n'], 1)} vs "
                     f"look-through effective N {_num(lt['look_through_effective_n'], 1)} — "
                     "the diversification illusion.</div>")
        parts.append("<table><thead><tr><th>Underlying</th><th>Total</th><th>Breakdown</th></tr></thead><tbody>")
        for e in lt["exposures"][:15]:
            src = " + ".join(f"{_pct(s['weight'])} {'direct' if s['source'] == 'direct' else 'via ' + s['source']}"
                             for s in sorted(e["sources"], key=lambda s: -s["weight"]))
            parts.append(f"<tr><td>{_esc(e['symbol'])}</td><td>{_pct(e['total_weight'])}</td>"
                         f"<td class='sub' style='text-align:left'>{_esc(src)}</td></tr>")
        parts.append("</tbody></table>")
        if lt.get("unmapped_weight", 0) > 0.001:
            parts.append(f"<div class='sub'>Unmapped (top-10 coverage tails): {_pct(lt['unmapped_weight'])}</div>")

    # narrative + disclosures
    if result.get("narrative"):
        parts.append("<h2>Summary</h2><p class='sub'>" + " ".join(_esc(s) for s in result["narrative"]) + "</p>")
    if result.get("disclosures"):
        parts.append("<div class='sub'>Notes: " + "; ".join(_esc(d) for d in result["disclosures"]) + "</div>")
    parts.append(f"<div class='disclaimer'>{_esc(result['compliance']['portfolio'])} "
                 f"{_esc(result['compliance']['whatif'])}</div>")
    return "".join(parts)
