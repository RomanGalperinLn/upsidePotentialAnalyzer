"""Render the per-stock report dict to one self-contained HTML document (§11).

Compact 3–5 pages, reusing the fund report's print CSS (page breaks, repeating
headers, page numbers) and standing disclaimer. Every image is a base64
``data:`` URI — there are no external URLs, so the document is offline-renderable
to PDF. All prose is descriptive; the only advice-negating boilerplate
(disclaimer, standing caveats, checklist header) is collected in
:data:`BOILERPLATE` so the full-document banned-phrase test can exempt it.
"""

from __future__ import annotations

import re
from html import escape, unescape
from typing import Any, Mapping, Sequence

from ..stock_checklist import CHECKLIST_HEADER
from ..stock_report import NOMINATIVE_NOTE, STOCK_CAVEATS
from .narrative import check_compliance
from .templates import DISCLAIMER, REPORT_CSS

#: Fixed advice-negating boilerplate (like the fund DISCLAIMER): these strings
#: deliberately contain negated advice words and are exempt from / stripped
#: before the generated-text banned-phrase gate (§13.10).
BOILERPLATE: tuple[str, ...] = (DISCLAIMER, CHECKLIST_HEADER, *STOCK_CAVEATS)


def _esc(v: Any) -> str:
    return escape("" if v is None else str(v))


def stock_report_filename(symbol: str, date_str: str, ext: str = "html") -> str:
    """`{TICKER}_{YYYY-MM-DD}_stock_report.html|pdf` (§11).

    The symbol is passed through :func:`security.safe_filename` so a stray
    unsanitized value can never introduce path separators or traversal (T3).
    """
    from ..security import safe_filename

    return f"{safe_filename(symbol.upper(), default='STOCK')}_{date_str}_stock_report.{ext}"


_STYLE_RE = re.compile(r"<style.*?</style>", re.S)
_SCRIPT_RE = re.compile(r"<script.*?</script>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def visible_text(html: str) -> str:
    """Human-readable prose only — CSS/script/markup stripped (§13.10 scan).

    The banned-phrase gate is about advice in the text, not CSS keywords like
    ``page-break-inside: avoid``, so those are removed before the check.
    """
    t = _SCRIPT_RE.sub(" ", _STYLE_RE.sub(" ", html))
    return unescape(_TAG_RE.sub(" ", t))


def compliance_scan(html: str) -> list[str]:
    """Banned phrases in the visible prose, exempting the fixed BOILERPLATE."""
    text = visible_text(html)
    for boiler in BOILERPLATE:
        text = text.replace(boiler, " ")
    return check_compliance(text)


# --- small render helpers -----------------------------------------------------


def _img(charts: Mapping[str, Any], key: str, alt: str) -> str:
    enc = (charts or {}).get(key)
    if not enc:
        return ""
    return f'<img class="chart" alt="{_esc(alt)}" src="data:image/png;base64,{enc}">'


def _bar(fraction: float | None) -> str:
    """A pure-CSS position bar (0..1), for the 52-week strip — no image needed."""
    if fraction is None:
        return ""
    pct = max(0.0, min(1.0, fraction)) * 100.0
    return (f"<div class='posbar'><div class='posfill' style='width:{pct:.1f}%'></div>"
            f"<div class='posdot' style='left:{pct:.1f}%'></div></div>")


def _kv(label: str, value: str) -> str:
    return f"<div class='kv'><span class='kvl'>{_esc(label)}</span><span class='kvv'>{_esc(value)}</span></div>"


# --- sections -----------------------------------------------------------------


def _render_identity(rep: Mapping[str, Any]) -> list[str]:
    d = rep["data"]
    logo = d.get("logo_data_uri") or ""
    out = ["<section class='identity'>", "<div class='idrow'>"]
    if logo:
        out.append(f"<img class='logo' alt='{_esc(d.get('name'))} logo' src='{_esc(logo)}'>")
    out.append("<div class='idtext'>")
    out.append(f"<h1>{_esc(d.get('name'))} <span class='ticker'>{_esc(d.get('symbol'))}</span></h1>")
    out.append(f"<p class='identity-line'>{_esc(d.get('identity_line'))}</p>")
    if d.get("description"):
        out.append(f"<p class='descr'>{_esc(d.get('description'))} "
                   f"<span class='attn'>(source: company profile)</span></p>")
    meta_bits = [b for b in [d.get("exchange"), d.get("industry"),
                             _money(d.get("market_cap"))] if b]
    if meta_bits:
        out.append("<p class='idmeta'>" + " · ".join(_esc(b) for b in meta_bits) + "</p>")
    out.append("</div></div>")
    out.append(f"<p class='nominative'>{_esc(NOMINATIVE_NOTE)}</p>")
    out.append(f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>")
    if rep.get("degraded"):
        for reason in rep.get("degraded_reasons", []):
            out.append(f"<p class='degraded'>⚠ {_esc(reason)}</p>")
    out.append("</section>")
    return out


def _render_global_eval(rep: Mapping[str, Any]) -> list[str]:
    ev = rep["evaluation"]
    out = ["<section class='geval'>", "<h2>Global Evaluation</h2>",
           f"<p class='headline'>{_esc(ev['headline'])}</p>",
           f"<p class='muted'>Headline metric: {_esc(ev['percentile_label'])} "
           f"(a transparent percentile, not a rating).</p>",
           f"<p class='muted'>{_esc(ev['note'])}</p>",
           "<table class='dims'><thead><tr><th>Dimension</th><th>Score</th>"
           "<th>Inputs (raw)</th></tr></thead><tbody>"]
    for dim in ev["dimensions"]:
        score = "n/a" if dim["score"] is None else f"{dim['score']:+.2f}"
        if not dim["available"]:
            score = "n/a"
        out.append(f"<tr><td>{_esc(dim['label'])}</td><td class='num'>{_esc(score)}</td>"
                   f"<td class='raw'>{_esc(_dim_inputs(dim))}</td></tr>")
    out.append("</tbody></table></section>")
    return out


def _dim_inputs(dim: Mapping[str, Any]) -> str:
    key, inp = dim["key"], dim.get("inputs") or {}
    if key == "analyst":
        return (f"upside {_pct(inp.get('upside'))}, target {_money(inp.get('target'))}, "
                f"{inp.get('n_analysts') or 'n/a'} analysts")
    if key == "valuation":
        bits = []
        for m, lbl in (("forward_pe", "fwd P/E"), ("pe", "P/E"), ("peg", "PEG")):
            if m in inp:
                bits.append(f"{lbl} {_mult(inp[m].get('own'))} vs {_mult(inp[m].get('peer_median'))} med")
        return "; ".join(bits) or "n/a"
    if key == "quality":
        return ", ".join(f"{m} {_pct(v.get('value')) if abs(v.get('value') or 0) < 5 else _num(v.get('value'))}"
                         for m, v in list(inp.items())[:4]) or "n/a"
    if key == "risk":
        return (f"β {_num(inp.get('beta'))} (R² {_num(inp.get('r2'))}) vs {inp.get('benchmark') or 'n/a'}, "
                f"σ {_pct(inp.get('volatility_annual'))}")
    if key == "momentum":
        return f"price vs 200d {_pct(inp.get('vs_200d'), signed=True)}"
    if key == "ownership":
        return (f"insider {_signed_score(inp.get('insider_score'))}, "
                f"institutional {_signed_score(inp.get('institutional_score'))}")
    return "n/a"


def _signed_score(v: Any) -> str:
    return "n/a" if v is None else f"{float(v):+.2f}"


def _render_key_points(rep: Mapping[str, Any]) -> list[str]:
    pts = rep.get("key_points") or []
    if not pts:
        return []
    out = ["<section class='keypoints'>", "<h2>Key Points</h2>", "<ul>"]
    out += [f"<li>{_esc(p['text'])}</li>" for p in pts]
    out.append("</ul></section>")
    return out


def _render_checklist_changes(rep: Mapping[str, Any]) -> list[str]:
    ch = rep["checklist"]
    out = ["<section class='checklist'>", "<h2>Checklist</h2>",
           f"<p class='muted'>{_esc(ch['header'])}</p>",
           "<table><thead><tr><th>Criterion</th><th>Value</th><th>Threshold</th>"
           "<th>Status</th><th>Source</th></tr></thead><tbody>"]
    for c in ch["criteria"]:
        badge = {"met": "met", "not_met": "not met", "n/a": "n/a"}[c["status"]]
        out.append(f"<tr class='st-{c['status'].replace('/', '')}'><td>{_esc(c['label'])}</td>"
                   f"<td class='num'>{_esc(c['value_str'])}</td>"
                   f"<td class='num'>{_esc(c['comparator'])} {_esc(c['threshold_str'])}</td>"
                   f"<td class='status'>{_esc(badge)}</td><td class='src'>{_esc(c['source'])}</td></tr>")
    out.append("</tbody></table>")
    out += _render_changes(rep.get("changes") or {})
    out.append("</section>")
    return out


def _render_changes(cr: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Changes since last report</h3>"]
    if not cr.get("has_prior"):
        out.append(f"<p class='muted'>{_esc(cr.get('note'))}</p>")
        return out
    out.append(f"<p class='muted'>Comparing {_esc(cr.get('prior_as_of'))} → "
               f"{_esc(cr.get('current_as_of'))}.</p>")
    changes = cr.get("changes") or []
    if not changes:
        out.append("<p class='muted'>No material changes since the last report.</p>")
    else:
        out.append("<ul>" + "".join(f"<li>{_esc(c['text'])}</li>" for c in changes) + "</ul>")
    return out


def _render_comparison(rep: Mapping[str, Any]) -> list[str]:
    comp = rep["comparison"]
    out = ["<section class='comparison'>", "<h2>Comparison &amp; Sector</h2>",
           _img(rep.get("charts"), "comparison", "Rebased performance vs benchmark and sector")]
    b, s = comp.get("benchmark") or {}, comp.get("sector") or {}
    out.append("<div class='relgrid'>")
    out.append(_rel_card("Market benchmark", b))
    out.append(_rel_card("Sector ETF", s))
    out.append("</div>")
    out += _render_peer_table(rep.get("peer_table") or {})
    out.append("</section>")
    return out


def _rel_card(title: str, rel: Mapping[str, Any]) -> str:
    if not rel or rel.get("symbol") is None:
        return f"<div class='relcard'><h4>{_esc(title)}</h4><p class='muted'>n/a</p></div>"
    return (f"<div class='relcard'><h4>{_esc(title)} — {_esc(rel.get('symbol'))}</h4>"
            f"{_kv('Beta', _num(rel.get('beta')))}{_kv('R²', _num(rel.get('r2')))}"
            f"{_kv('Correlation', _num(rel.get('correlation')))}</div>")


def _render_peer_table(pt: Mapping[str, Any]) -> list[str]:
    if not pt or not pt.get("peers"):
        return ["<p class='muted'>No peer comparison available.</p>"]
    cols = pt["columns"]
    out = [f"<p class='muted'>Peers: {_esc(pt.get('selection_method'))} "
           f"Median over available values only (count shown).</p>",
           "<table class='peers'><thead><tr><th>Symbol</th>"]
    out += [f"<th>{_esc(c['label'])}</th>" for c in cols]
    out.append("</tr></thead><tbody>")
    own = pt["own"]
    out.append("<tr class='ownrow'><td>" + _esc(own["symbol"]) + " (this)</td>"
               + "".join(f"<td class='num'>{_esc(own['cells'][c['key']]['str'])}</td>" for c in cols) + "</tr>")
    for r in pt["peers"]:
        adr = " <span class='adr'>ADR</span>" if r.get("is_adr") else ""
        out.append("<tr><td>" + _esc(r["symbol"]) + adr + "</td>"
                   + "".join(f"<td class='num'>{_esc(r['cells'][c['key']]['str'])}</td>" for c in cols) + "</tr>")
    out.append("<tr class='medrow'><td>Peer median</td>"
               + "".join(f"<td class='num'>{_esc(pt['median'][c['key']]['str'])}"
                         f"<span class='cnt'> (n={pt['counts'][c['key']]})</span></td>" for c in cols) + "</tr>")
    out.append("</tbody></table>")
    return out


def _render_five_year(rep: Mapping[str, Any]) -> list[str]:
    fy = rep["five_year"]
    out = ["<section class='fiveyear'>", "<h2>5-Year History</h2>",
           _img(rep.get("charts"), "five_year", "Five-year rebased total return"),
           _img(rep.get("charts"), "drawdown", "Five-year drawdown"),
           f"<p class='muted'>{_esc(fy.get('basis_note'))}</p>"]
    if fy.get("truncated"):
        out.append(f"<p class='muted'>{_esc(fy.get('truncation_note'))}</p>")
    out.append("</section>")
    return out


def _render_key_figures(rep: Mapping[str, Any]) -> list[str]:
    kf = rep["key_figures"]
    out = ["<section class='keyfigs'>", "<h2>Fundamentals &amp; Key Figures</h2>"]
    if kf.get("as_of"):
        out.append(f"<p class='muted'>Fiscal as-of {_esc(kf.get('as_of'))}. {_esc(kf.get('note'))}</p>")
    out.append("<div class='figgrid'>")
    for f in kf["figures"]:
        note = f" <span class='fignote'>({_esc(f['note'])})</span>" if f.get("note") else ""
        out.append(f"<div class='fig'><span class='figl'>{_esc(f['label'])}</span>"
                   f"<span class='figv'>{_esc(f['str'])}{note}</span></div>")
    out.append("</div>")
    w = kf.get("week52")
    if w:
        out.append("<div class='week52'><h4>52-week position</h4>"
                   f"<div class='w52row'><span>{_money(w.get('low'))}</span>{_bar(w.get('position'))}"
                   f"<span>{_money(w.get('high'))}</span></div>"
                   f"<p class='muted'>Current {_money(w.get('current'))} · {_esc(w.get('position_str'))} of range</p></div>")
    if kf.get("next_earnings_date"):
        out.append(f"<p class='nextearn'>Next earnings date: <strong>{_esc(kf['next_earnings_date'])}</strong></p>")
    out += _render_earnings(rep.get("earnings") or {})
    out += _render_valuation_history(rep.get("valuation_history") or {})
    out += _render_technicals(rep.get("technicals") or {})
    out += _render_dividends_ownership(rep)
    out.append("</section>")
    return out


def _render_earnings(e: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Earnings</h3>"]
    if not e.get("available"):
        out.append(f"<p class='muted'>{_esc(e.get('note'))}</p>")
        return out
    out.append(_mini_bars("Revenue (5y)", e.get("revenue_series") or []))
    out.append(_mini_bars("Diluted EPS (5y)", e.get("eps_series") or []))
    surprises = e.get("surprises") or []
    if surprises:
        out.append("<table class='surprises'><thead><tr><th>Period</th><th>Actual</th>"
                   "<th>Estimate</th><th>Surprise</th></tr></thead><tbody>")
        for s in surprises:
            out.append(f"<tr><td>{_esc(s.get('date'))}</td><td class='num'>{_num(s.get('actual'))}</td>"
                       f"<td class='num'>{_num(s.get('estimated'))}</td>"
                       f"<td class='num'>{_pct(s.get('surprise_pct'), signed=True)}</td></tr>")
        out.append("</tbody></table>")
    elif e.get("surprises_note"):
        out.append(f"<p class='muted'>{_esc(e.get('surprises_note'))}</p>")
    return out


def _mini_bars(title: str, series: Sequence[Mapping[str, Any]]) -> str:
    vals = [s.get("value") for s in series if s.get("value") is not None]
    if not vals:
        return ""
    hi = max(abs(v) for v in vals) or 1.0
    bars = ""
    for s in series:
        v = s.get("value")
        h = 0 if v is None else max(2.0, abs(v) / hi * 40.0)
        bars += (f"<div class='mb'><div class='mbbar' style='height:{h:.0f}px'></div>"
                 f"<div class='mblab'>{_esc(str(s.get('date'))[:4])}</div></div>")
    return f"<div class='minibars'><h4>{_esc(title)}</h4><div class='mbrow'>{bars}</div></div>"


def _render_valuation_history(vh: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Valuation vs own history</h3>"]
    if not vh.get("available"):
        out.append(f"<p class='muted'>{_esc(vh.get('note'))}</p>")
    else:
        out.append(f"<p>{_esc(vh.get('summary'))}</p>")
    return out


def _render_technicals(t: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Technical analysis</h3>"]
    if not t.get("available"):
        out.append("<p class='muted'>Insufficient price history for technical indicators.</p>")
        return out
    strip = [("Price", _money(t.get("price"))), ("50-day avg", _money(t.get("sma50"))),
             ("200-day avg", _money(t.get("sma200"))), ("RSI(14)", _num(t.get("rsi14"), 0)),
             ("12-1 momentum", _pct(t.get("momentum_12_1"), signed=True)),
             ("Ann. volatility", _pct(t.get("volatility_annual")))]
    out.append("<div class='figgrid'>" + "".join(
        f"<div class='fig'><span class='figl'>{_esc(l)}</span><span class='figv'>{_esc(v)}</span></div>"
        for l, v in strip) + "</div>")
    for s in t.get("sentences") or []:
        out.append(f"<p class='tech'>{_esc(s)}</p>")
    out.append(f"<p class='muted'>{_esc(t.get('note'))}</p>")
    return out


def _render_dividends_ownership(rep: Mapping[str, Any]) -> list[str]:
    div, own = rep.get("dividends") or {}, rep.get("ownership") or {}
    out = ["<h3>Dividends &amp; Ownership</h3>", f"<p>{_esc(div.get('summary'))}</p>"]
    ins, inst = own.get("insider") or {}, own.get("institutional") or {}
    if ins.get("available"):
        out.append(f"<p>{_esc(ins.get('summary'))} <span class='muted'>{_esc(ins.get('note'))}</span></p>")
    if inst.get("available"):
        out.append(f"<p>{_esc(inst.get('summary'))} <span class='muted'>{_esc(inst.get('note'))}</span></p>")
    return out


def _render_provenance(rep: Mapping[str, Any]) -> list[str]:
    prov = rep.get("provenance") or []
    out = ["<section class='provenance'>", "<h2>Provenance &amp; Methodology</h2>",
           "<table><thead><tr><th>Block</th><th>Source</th><th>As of</th>"
           "<th>Method / formula</th></tr></thead><tbody>"]
    for p in prov:
        out.append(f"<tr><td>{_esc(p['block'])}</td><td>{_esc(p['source'])}</td>"
                   f"<td>{_esc(p.get('as_of'))}</td><td>{_esc(p['formula'])}</td></tr>")
    out.append("</tbody></table>")
    for cav in rep.get("caveats") or []:
        out.append(f"<p class='muted'>{_esc(cav)}</p>")
    out.append("</section>")
    return out


def _render_glossary(rep: Mapping[str, Any]) -> list[str]:
    entries = rep.get("glossary") or []
    if not entries:
        return []
    out = ["<section class='glossary'>", "<h2>Glossary</h2>", "<dl>"]
    for e in entries:
        out.append(f"<dt data-term='{_esc(e['key'])}'>{_esc(e['term'])}</dt>"
                   f"<dd>{_esc(e['definition'])}</dd>")
    out.append("</dl></section>")
    return out


# --- number formatting (shared with sections) --------------------------------


def _pct(v: Any, places: int = 1, signed: bool = False) -> str:
    return "n/a" if v is None else f"{float(v) * 100.0:{'+' if signed else ''}.{places}f}%"


def _num(v: Any, places: int = 2) -> str:
    return "n/a" if v is None else f"{float(v):.{places}f}"


def _mult(v: Any, places: int = 1) -> str:
    return "n/a" if v is None else f"{float(v):.{places}f}×"


def _money(v: Any) -> str:
    if v is None:
        return "n/a"
    v = float(v)
    a = abs(v)
    if a >= 1e12:
        return f"${v / 1e12:.2f}T"
    if a >= 1e9:
        return f"${v / 1e9:.2f}B"
    if a >= 1e6:
        return f"${v / 1e6:.2f}M"
    if a >= 100:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


# --- extra CSS layered on top of the shared report stylesheet ----------------

_STOCK_CSS = """
.identity .idrow{display:flex;gap:16px;align-items:flex-start}
.identity .logo{width:64px;height:64px;border-radius:10px;object-fit:contain;background:#fff}
.identity h1{margin:0 0 4px 0;font-size:20px}
.identity .ticker{color:#667;font-weight:600;font-size:15px}
.identity .identity-line{margin:2px 0;font-weight:500}
.identity .descr{margin:4px 0;color:#334}
.identity .attn,.identity .nominative,.cnt,.fignote{color:#889;font-size:11px}
.degraded{color:#8a5a00;background:#fff7e6;padding:4px 8px;border-radius:4px;margin:3px 0;font-size:12px}
.dims td.raw{font-size:11px;color:#445}
.figgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:4px 16px}
.fig{display:flex;justify-content:space-between;border-bottom:1px dotted #dde;padding:2px 0}
.figl{color:#556}.figv{font-variant-numeric:tabular-nums;font-weight:500}
.kv{display:flex;justify-content:space-between;font-size:12px}
.relgrid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:8px 0}
.relcard{border:1px solid #e6e8ef;border-radius:6px;padding:8px 10px}
.relcard h4{margin:0 0 4px 0;font-size:12px}
.posbar{position:relative;flex:1;height:8px;background:#eef;border-radius:4px;margin:0 8px}
.posfill{position:absolute;left:0;top:0;height:8px;background:#cdd6f5;border-radius:4px}
.posdot{position:absolute;top:-2px;width:4px;height:12px;background:#334;border-radius:2px;transform:translateX(-2px)}
.w52row{display:flex;align-items:center;font-size:12px}
.minibars .mbrow{display:flex;gap:8px;align-items:flex-end;height:52px}
.mb{display:flex;flex-direction:column;align-items:center;justify-content:flex-end}
.mbbar{width:22px;background:#7c93d8;border-radius:2px 2px 0 0}
.mblab{font-size:10px;color:#667;margin-top:2px}
.peers .ownrow{background:#f3f6ff;font-weight:600}
.peers .medrow{border-top:2px solid #ccd;font-weight:600}
.adr{font-size:9px;background:#eef;padding:0 3px;border-radius:3px;color:#556}
.status{font-weight:600}
tr.st-met .status{color:#2e7d4b}
tr.st-not_met .status{color:#a23}
tr.st-na .status{color:#889}
.glossary dt{font-weight:600;margin-top:6px}
.glossary dd{margin:0 0 4px 0;color:#334;font-size:12px}
.tech{margin:2px 0}
"""


def render_stock_html(rep: Mapping[str, Any]) -> str:
    """Assemble the full self-contained HTML document for a stock report."""
    symbol = _esc(rep.get("symbol"))
    name = _esc((rep.get("data") or {}).get("name"))
    parts: list[str] = [f"<style>{REPORT_CSS}{_STOCK_CSS}</style><div class='page'>"]
    parts += _render_identity(rep)
    parts += _render_global_eval(rep)
    parts += _render_key_points(rep)
    parts += _render_checklist_changes(rep)
    parts.append("<div class='page-break'></div>")
    parts += _render_comparison(rep)
    parts += _render_five_year(rep)
    parts.append("<div class='page-break'></div>")
    parts += _render_key_figures(rep)
    parts.append("<div class='page-break'></div>")
    parts += _render_provenance(rep)
    parts += _render_glossary(rep)
    parts.append(f"<footer>{_esc(DISCLAIMER)}<br>Per-stock report for {name} ({symbol}), "
                 f"generated {_esc(rep.get('generated_at'))}.</footer></div>")
    body = "".join(parts)
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f"<title>{symbol} stock report</title>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"</head><body>{body}</body></html>\n")
