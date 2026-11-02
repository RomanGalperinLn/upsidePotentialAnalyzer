"""Render the per-stock report dict to one self-contained HTML document (§11).

Reuses the fund report's print CSS and standing disclaimer, layering the
stock-specific stylesheet (including this document's ``@page`` rule: margins,
running header, page numbers) on top. Every image is a base64 ``data:`` URI, so
the document renders offline to PDF; the only ``http`` references anywhere are
the *navigational* anchors in the Recent-headlines block (§B3), never a loaded
resource.

Two presentation rules run through every section:

* **Page-1 hierarchy (§2.2).** Identity, then a snapshot band answering price /
  day move / analyst view / what changed, then the confidence line. Analysis
  follows. The reader gets the answer before the apparatus.
* **No n/a walls (§2.1).** Blocks route through :mod:`.collapse`: a grid whose
  cells are mostly dashes collapses to one informative line that still carries
  the facts that exist, and a block with nothing at all is omitted with a note.

All prose is descriptive; the only advice-negating boilerplate (disclaimer,
standing caveats, checklist header) is collected in :data:`BOILERPLATE` so the
full-document banned-phrase test can exempt it.
"""

from __future__ import annotations

import re
from html import escape, unescape
from typing import Any, Mapping, Sequence

from .. import format as fmt
from ..stock_checklist import CHECKLIST_HEADER
from ..stock_eval import METRIC_LABELS
from ..stock_report import NOMINATIVE_NOTE, STOCK_CAVEATS
from . import collapse
from .narrative import check_compliance
from .news_block import NEWS_CSS, NEWS_METHODOLOGY, render_news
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


def _css_len(value: float, unit: str = "%") -> str:
    """A CSS length for an inline style attribute.

    The ONLY numeric formatting in this module that does not come from
    :mod:`fund_analyzer.format` — because these are geometry, not figures a
    reader interprets. Isolated in one function so the §3.2 grep can prove no
    other ad-hoc formatting survives in the builder.
    """
    return f"{value:.1f}{unit}" if unit == "%" else f"{value:.0f}{unit}"


def _img(charts: Mapping[str, Any], key: str, alt: str) -> str:
    enc = (charts or {}).get(key)
    if not enc:
        return ""
    return f'<img class="chart" alt="{_esc(alt)}" src="data:image/png;base64,{enc}">'


def _bar(fraction: float | None) -> str:
    """A pure-CSS position bar (0..1), for the 52-week strip — no image needed."""
    if fraction is None:
        return ""
    pct = _css_len(max(0.0, min(1.0, fraction)) * 100.0)
    return (f"<div class='posbar'><div class='posfill' style='width:{pct}'></div>"
            f"<div class='posdot' style='left:{pct}'></div></div>")


def _kv(label: str, value: str) -> str:
    return f"<div class='kv'><span class='kvl'>{_esc(label)}</span><span class='kvv'>{_esc(value)}</span></div>"


def _note(text: str) -> str:
    """The one-line replacement a collapsed or omitted block leaves behind."""
    return f"<p class='thin-note'>{_esc(text)}</p>"


def _intro(text: str) -> str:
    """A section's intro line. Marked so it cannot be split from what follows."""
    return f"<p class='section-intro'>{_esc(text)}</p>"


def _figblock(heading: str, figure: str) -> str:
    """Bind a heading to the figure beneath it into one unbreakable unit.

    ``break-after: avoid`` on the heading is not enough: WeasyPrint will still
    strand an ``<h2>`` at the foot of a page and start its chart on the next
    one, which is exactly the orphan §2.6 forbids. Wrapping the pair in a
    ``break-inside: avoid`` box makes them move together.
    """
    if not figure:
        return heading
    return f"<div class='figblock'>{heading}{figure}</div>"


def _sign_class(value: Any) -> str:
    """``pos``/``neg``/`` `` — colour for a signed figure."""
    if fmt.is_missing(value):
        return ""
    return "pos" if float(value) > 0 else ("neg" if float(value) < 0 else "")


def _min_ratio(rep: Mapping[str, Any]) -> float:
    """This report's collapse threshold (config-tunable, §2.1)."""
    try:
        return float(rep.get("min_data_ratio", collapse.DEFAULT_MIN_DATA_RATIO))
    except (TypeError, ValueError):
        return collapse.DEFAULT_MIN_DATA_RATIO


# --- identity + page-1 snapshot band (§2.2) ----------------------------------


def _render_identity(rep: Mapping[str, Any]) -> list[str]:
    d = rep["data"]
    logo = d.get("logo_data_uri") or ""
    name = d.get("name") or d.get("symbol")
    symbol = d.get("symbol")
    out = ["<section class='identity'>", "<div class='idrow'>"]
    if logo:
        # The monogram fallback is a real styled SVG, not a missing image: give
        # it the same frame as a fetched logo so degraded mode looks designed.
        cls = "logo mono" if d.get("logo_is_monogram") else "logo"
        out.append(f"<img class='{cls}' alt='{_esc(name)} logo' src='{_esc(logo)}'>")
    out.append("<div class='idtext'>")
    # When no company name is known the H1 is the ticker alone — repeating it as
    # "AAPL AAPL" is what a broken template looks like.
    if str(name).upper() == str(symbol).upper():
        out.append(f"<h1>{_esc(symbol)}</h1>")
    else:
        out.append(f"<h1>{_esc(name)} <span class='ticker'>{_esc(symbol)}</span></h1>")
    out.append(f"<p class='identity-line'>{_esc(d.get('identity_line'))}</p>")
    if d.get("description"):
        out.append(f"<p class='descr'>{_esc(d.get('description'))} "
                   f"<span class='attn'>(source: company profile)</span></p>")
    chips = [b for b in [d.get("exchange"), d.get("industry"),
                         d.get("currency"), fmt.money(d.get("market_cap"))]
             if b and b != fmt.NA]
    if chips:
        out.append("<p class='idmeta'>"
                   + "".join(f"<span class='chip'>{_esc(c)}</span>" for c in chips)
                   + "</p>")
    out.append("</div></div>")
    out.append("</section>")
    return out


def _stat(label: str, value: str, context: str = "", value_class: str = "") -> str:
    cls = f"statv {value_class}".strip()
    ctx = f"<span class='statc'>{context}</span>" if context else ""
    return (f"<div class='stat'><span class='statl'>{_esc(label)}</span>"
            f"<span class='{cls}'>{_esc(value)}</span>{ctx}</div>")


def _render_snapshot(rep: Mapping[str, Any]) -> list[str]:
    """The page-1 answer band: price, day move, analyst view, what changed (§2.2).

    Cards are built only for the facts that exist; a card is never rendered as a
    frame around a dash. If nothing at all is available the whole band collapses
    to one line, which is the honest shape for a security with no market data.
    """
    d = rep["data"]
    cards: list[str] = []

    # 1. Price and day move. `price` is the same quote field the fund table and
    #    holding detail use (§13.1); the day move is close-to-close and carries
    #    its own date, because on a Monday the freshest close is not today's.
    price_value = d.get("price") if not fmt.is_missing(d.get("price")) else d.get("last_close")
    if not fmt.is_missing(price_value):
        move_pct = d.get("day_change_pct")
        bits = []
        if not fmt.is_missing(move_pct):
            bits.append(f"<span class='{_sign_class(move_pct)}'>"
                        f"{_esc(fmt.pct(move_pct, signed=True))}</span> day move")
        if d.get("day_move_as_of"):
            bits.append(f"closes to {_esc(d['day_move_as_of'])}")
        cards.append(_stat("Price", fmt.price(price_value), " · ".join(bits)))

    # 2. Analyst consensus.
    if not fmt.is_missing(d.get("target")):
        n = d.get("n_analysts")
        stat_word = d.get("target_stat") or "consensus"
        bits = []
        if not fmt.is_missing(d.get("upside")):
            bits.append(f"<span class='{_sign_class(d.get('upside'))}'>"
                        f"{_esc(fmt.pct(d.get('upside'), signed=True))}</span> vs price")
        if n:
            bits.append(f"{_esc(n)} analyst" + ("" if int(n) == 1 else "s") + f" ({_esc(stat_word)})")
        cards.append(_stat("Analyst consensus target", fmt.price(d.get("target")),
                           " · ".join(bits)))
    elif d.get("n_analysts"):
        cards.append(_stat("Analyst consensus target", fmt.NA,
                           f"{_esc(d['n_analysts'])} analysts, no consensus target published"))

    # 3. What changed since the last run.
    cr = rep.get("changes") or {}
    if cr.get("has_prior"):
        n_changes = len(cr.get("changes") or [])
        value = "No material changes" if not n_changes else (
            f"{n_changes} change" + ("" if n_changes == 1 else "s"))
        cards.append(_stat("Since the last report", value,
                           f"compared with {_esc(cr.get('prior_as_of'))}"))
    else:
        cards.append(_stat("Since the last report", "First snapshot",
                           "changes appear from the next run onward"))

    if not cards:
        return [_note("No market data available for this security — price, "
                      "consensus and change tracking all require a quote.")]
    return ["<section class='snapshot'>", "<div class='statrow'>", *cards,
            "</div>", "</section>"]


def _render_confidence(rep: Mapping[str, Any]) -> list[str]:
    """The confidence line (§2.7) — a designed element, not a footnote."""
    dq = rep.get("data_quality") or {}
    line = dq.get("line")
    if not line:
        return []
    flags = [f for f in dq.get("facts", []) if not f.get("ok")]
    mark = " confidence-warn" if flags else ""
    return [f"<div class='dataquality{mark}'><span class='dql'>Confidence</span> "
            f"{_esc(line)}</div>"]


def _render_disclaimer(rep: Mapping[str, Any]) -> list[str]:
    """Nominative note + standing disclaimer + any degradation notes.

    Sits BELOW the snapshot band: it used to occupy the top of page 1, pushing
    every fact the reader came for beneath a hundred words of boilerplate.
    """
    out = [f"<p class='nominative'>{_esc(NOMINATIVE_NOTE)}</p>",
           f"<div class='disclaimer'>{_esc(DISCLAIMER)}</div>"]
    if rep.get("degraded"):
        for reason in rep.get("degraded_reasons", []):
            out.append(f"<p class='degraded'>{_esc(reason)}</p>")
    return out


# --- global evaluation --------------------------------------------------------


def _render_global_eval(rep: Mapping[str, Any]) -> list[str]:
    ev = rep["evaluation"]
    out = ["<section class='geval'>", "<h2>Global evaluation</h2>",
           f"<p class='headline'>{_esc(ev['headline'])}</p>",
           _intro(f"Headline metric: {ev['percentile_label']} "
                  f"(a transparent percentile, not a rating). {ev['note']}"),
           "<table class='dims'><thead><tr><th class='txt'>Dimension</th>"
           "<th>Score (−1 to +1)</th>"
           "<th class='txt'>Measured inputs</th></tr></thead><tbody>"]
    for dim in ev["dimensions"]:
        score = fmt.score(dim["score"]) if dim["available"] else fmt.NA
        inputs = _dim_inputs(dim)
        cell = (f"<td class='raw txt'>{_esc(inputs)}</td>" if inputs
                else "<td class='raw txt na'>not measured</td>")
        out.append(f"<tr><td class='txt'>{_esc(dim['label'])}</td>"
                   f"<td class='num'>{_esc(score)}</td>{cell}</tr>")
    out.append("</tbody></table></section>")
    return out


def _metric_label(key: str) -> str:
    """A human label for a metric key — never the raw ``snake_case`` field."""
    return METRIC_LABELS.get(key) or key.replace("_", " ").capitalize()


def _dim_inputs(dim: Mapping[str, Any]) -> str:
    """The measured inputs behind one dimension, as prose.

    Returns "" when nothing was measured, so the renderer can say so once
    instead of emitting "insider n/a, institutional n/a" — an n/a cell wearing
    a sentence (§2.1). Every clause is dropped individually when its own value
    is missing, so no "29.8× vs n/a med" survives either.
    """
    key, inp = dim["key"], dim.get("inputs") or {}
    bits: list[str] = []

    if key == "analyst":
        if not fmt.is_missing(inp.get("upside")):
            bits.append(f"upside {fmt.pct(inp.get('upside'), signed=True)}")
        if not fmt.is_missing(inp.get("target")):
            bits.append(f"target {fmt.price(inp.get('target'))}")
        if inp.get("n_analysts"):
            bits.append(f"{inp['n_analysts']} analysts")
    elif key == "valuation":
        for metric, label in (("forward_pe", "forward P/E"), ("pe", "P/E"), ("peg", "PEG")):
            entry = inp.get(metric) or {}
            own, median = entry.get("own"), entry.get("peer_median")
            if fmt.is_missing(own):
                continue
            if fmt.is_missing(median):
                bits.append(f"{label} {fmt.mult(own)}")
            else:
                bits.append(f"{label} {fmt.mult(own)} vs {fmt.mult(median)} peer median")
    elif key == "quality":
        for metric, entry in list(inp.items())[:4]:
            value = (entry or {}).get("value")
            if fmt.is_missing(value):
                continue
            shown = fmt.pct(value) if abs(float(value)) < 5 else fmt.num(value)
            bits.append(f"{_metric_label(metric)} {shown}")
    elif key == "risk":
        if not fmt.is_missing(inp.get("beta")):
            r2 = inp.get("r2")
            tail = f" (R² {fmt.num(r2)})" if not fmt.is_missing(r2) else ""
            against = f" vs {inp['benchmark']}" if inp.get("benchmark") else ""
            bits.append(f"beta {fmt.num(inp.get('beta'))}{tail}{against}")
        if not fmt.is_missing(inp.get("volatility_annual")):
            bits.append(f"annualized volatility {fmt.pct(inp.get('volatility_annual'))}")
    elif key == "momentum":
        if not fmt.is_missing(inp.get("vs_200d")):
            bits.append(f"price vs 200-day average {fmt.pct(inp.get('vs_200d'), signed=True)}")
    elif key == "ownership":
        # These are sub-scores, so say so — a bare "insider −0.54" reads like a
        # dollar figure or a percentage to anyone who has not read the appendix.
        if not fmt.is_missing(inp.get("insider_score")):
            bits.append(f"insider sub-score {fmt.score(inp.get('insider_score'))}")
        if not fmt.is_missing(inp.get("institutional_score")):
            bits.append(f"institutional sub-score {fmt.score(inp.get('institutional_score'))}")

    return "; ".join(bits)


def _render_key_points(rep: Mapping[str, Any]) -> list[str]:
    pts = rep.get("key_points") or []
    if not pts:
        return []
    out = ["<section class='keypoints'>", "<h2>Key points</h2>", "<ul>"]
    out += [f"<li>{_esc(p['text'])}</li>" for p in pts]
    out.append("</ul></section>")
    return out


# --- checklist ----------------------------------------------------------------

_STATUS_WORD = {"met": "met", "not_met": "not met", "n/a": "not measured"}


def _render_checklist_changes(rep: Mapping[str, Any]) -> list[str]:
    ch = rep["checklist"]
    criteria = ch["criteria"]
    measured = [c for c in criteria if c["status"] != "n/a"]
    out = ["<section class='checklist'>", "<h2>Checklist</h2>",
           _intro(ch["header"])]
    if not measured:
        out.append(_note(
            f"None of the {len(criteria)} configured checks could be measured for "
            "this security — they need fundamentals and a price history the data "
            "provider does not supply here."))
        out += _render_changes(rep.get("changes") or {})
        out.append("</section>")
        return out
    if len(measured) < len(criteria):
        out.append(_note(f"{len(measured)} of {len(criteria)} checks could be measured; "
                         "the rest are listed as not measured."))
    out.append("<table class='zebra'><thead><tr><th class='txt'>Criterion</th><th>Value</th>"
               "<th>Threshold</th><th class='txt'>Status</th>"
               "<th class='txt'>Source</th></tr></thead><tbody>")
    for c in criteria:
        badge = _STATUS_WORD[c["status"]]
        threshold = f"{c['comparator']} {c['threshold_str']}".strip()
        out.append(f"<tr class='st-{c['status'].replace('/', '')}'>"
                   f"<td class='txt'>{_esc(c['label'])}</td>"
                   f"<td class='num'>{_esc(c['value_str'])}</td>"
                   f"<td class='num'>{_esc(threshold)}</td>"
                   f"<td class='status txt'>{_esc(badge)}</td>"
                   f"<td class='src txt'>{_esc(c['source'])}</td></tr>")
    out.append("</tbody></table>")
    out += _render_changes(rep.get("changes") or {})
    out.append("</section>")
    return out


def _render_changes(cr: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Changes since the last report</h3>"]
    if not cr.get("has_prior"):
        out.append(_note(cr.get("note") or ""))
        return out
    out.append(_intro(f"Comparing {cr.get('prior_as_of')} → {cr.get('current_as_of')}."))
    changes = cr.get("changes") or []
    if not changes:
        out.append(_note("No material changes since the last report."))
    else:
        out.append("<ul>" + "".join(f"<li>{_esc(c['text'])}</li>" for c in changes) + "</ul>")
    return out


# --- comparison & peers -------------------------------------------------------


def _render_comparison(rep: Mapping[str, Any]) -> list[str]:
    comp = rep["comparison"]
    out = ["<section class='comparison'>",
           _figblock("<h2>Comparison &amp; sector</h2>",
                     _img(rep.get("charts"), "comparison",
                          "Rebased performance vs benchmark and sector"))]
    cards = [c for c in (_rel_card("Market benchmark", comp.get("benchmark") or {}),
                         _rel_card("Sector ETF", comp.get("sector") or {})) if c]
    if cards:
        out.append("<div class='relgrid'>" + "".join(cards) + "</div>")
    else:
        out.append(_note("Neither a market benchmark nor a sector ETF could be "
                         "regressed against this security's price history."))
    out += _render_peer_table(rep.get("peer_table") or {}, _min_ratio(rep))
    out.append("</section>")
    return out


def _rel_card(title: str, rel: Mapping[str, Any]) -> str:
    """One beta/R²/correlation card — or "" when there is nothing to put in it.

    A titled card containing a single dash is an empty frame with a heading,
    which §2.1 forbids; the caller replaces the whole row with one note.
    """
    if not rel or rel.get("symbol") is None:
        return ""
    values = [rel.get("beta"), rel.get("r2"), rel.get("correlation")]
    if collapse.present_count(values) == 0:
        return ""
    return (f"<div class='relcard'><h4>{_esc(title)} — {_esc(rel.get('symbol'))}</h4>"
            f"{_kv('Beta', fmt.num(rel.get('beta')))}{_kv('R²', fmt.num(rel.get('r2')))}"
            f"{_kv('Correlation', fmt.num(rel.get('correlation')))}</div>")


def _render_peer_table(pt: Mapping[str, Any], min_ratio: float) -> list[str]:
    """Side-by-side peer ratios, or one line when the grid would be mostly dashes."""
    if not pt or not pt.get("peers"):
        return [_note("No peer set is available for this security, so the "
                      "side-by-side comparison and peer medians are omitted.")]
    cols = pt["columns"]
    own, peers = pt["own"], pt["peers"]
    cells = ([own["cells"][c["key"]]["value"] for c in cols]
             + [r["cells"][c["key"]]["value"] for r in peers for c in cols])
    verdict = collapse.assess(cells, min_ratio=min_ratio)

    if not verdict.render:
        # Still deliver whatever IS comparable — the collapse replaces the grid,
        # not the information.
        usable = [c["label"] for c in cols if pt["counts"].get(c["key"], 0) > 0]
        n_peers = len(peers)
        head = (f"Only {n_peers} peer" + ("" if n_peers == 1 else "s")
                + " with comparable data")
        detail = (f"; {verdict.counts_phrase} cells populated"
                  + (f", comparable on {', '.join(usable)}" if usable else ""))
        return [_note(head + detail + ". The side-by-side table and peer medians "
                      "are omitted rather than shown as a grid of dashes.")]

    out = [_intro(f"Peers: {pt.get('selection_method')} Median over available "
                  "values only; the contributing count is shown."),
           "<table class='peers zebra'><thead><tr><th class='txt'>Symbol</th>"]
    out += [f"<th>{_esc(c['label'])}</th>" for c in cols]
    out.append("</tr></thead><tbody>")
    out.append("<tr class='ownrow'><td class='txt'>" + _esc(own["symbol"]) + " (this)</td>"
               + "".join(f"<td class='num'>{_esc(own['cells'][c['key']]['str'])}</td>"
                         for c in cols) + "</tr>")
    for r in peers:
        adr = " <span class='adr'>ADR</span>" if r.get("is_adr") else ""
        out.append("<tr><td class='txt'>" + _esc(r["symbol"]) + adr + "</td>"
                   + "".join(f"<td class='num'>{_esc(r['cells'][c['key']]['str'])}</td>"
                             for c in cols) + "</tr>")
    # A median over zero observations is not a median: show a dash, not "n/a (n=0)".
    median_cells = []
    for c in cols:
        n = pt["counts"].get(c["key"], 0)
        if n:
            median_cells.append(f"<td class='num'>{_esc(pt['median'][c['key']]['str'])}"
                                f"<span class='cnt'> (n={n})</span></td>")
        else:
            median_cells.append("<td class='num na'>—</td>")
    out.append("<tr class='medrow'><td class='txt'>Peer median</td>"
               + "".join(median_cells) + "</tr>")
    out.append("</tbody></table>")
    return out


def _render_five_year(rep: Mapping[str, Any]) -> list[str]:
    fy = rep["five_year"]
    charts = rep.get("charts") or {}
    figures = [_img(charts, "five_year", "Five-year rebased total return"),
               _img(charts, "drawdown", "Five-year drawdown")]
    if not any(figures):
        return ["<section class='fiveyear'>", "<h2>Five-year history</h2>",
                _note("Not enough price history to draw the five-year "
                      "performance and drawdown charts."), "</section>"]
    out = ["<section class='fiveyear'>",
           _figblock("<h2>Five-year history</h2>", figures[0]),
           *figures[1:], _note(fy.get("basis_note") or "")]
    if fy.get("truncated"):
        out.append(_note(fy.get("truncation_note") or ""))
    out.append("</section>")
    return out


# --- fundamentals -------------------------------------------------------------


def _render_key_figures(rep: Mapping[str, Any]) -> list[str]:
    """The key-figures grid, collapsing when the provider covers little (§2.1)."""
    kf = rep["key_figures"]
    figures = kf["figures"]
    min_ratio = _min_ratio(rep)
    verdict = collapse.assess([f["value"] for f in figures], min_ratio=min_ratio)

    out = ["<section class='keyfigs'>", "<h2>Fundamentals &amp; key figures</h2>"]

    if verdict.omitted:
        out.append(_note("Fundamentals unavailable for this security — the key-figures "
                         "table requires a fundamentals data provider."))
    elif verdict.collapsed:
        shown = [f for f in figures if not fmt.is_missing(f["value"])]
        detail = " · ".join(f"{f['label']} {f['str']}" for f in shown)
        out.append(_note(
            f"Fundamentals are largely undisclosed for this security — the provider "
            f"supplies {verdict.counts_phrase} key figures, so the table is replaced by "
            f"the figures that exist: {detail}."))
    else:
        if kf.get("as_of"):
            out.append(_intro(f"Fiscal as-of {kf.get('as_of')}. {kf.get('note')}"))
        out.append("<div class='figgrid'>")
        for f in figures:
            note = f" <span class='fignote'>({_esc(f['note'])})</span>" if f.get("note") else ""
            cls = "figv na" if fmt.is_missing(f["value"]) else "figv"
            out.append(f"<div class='fig'><span class='figl'>{_esc(f['label'])}</span>"
                       f"<span class='{cls}'>{_esc(f['str'])}{note}</span></div>")
        out.append("</div>")

    w = kf.get("week52")
    if w and collapse.present_count([w.get("low"), w.get("high"), w.get("current")]) == 3:
        out.append("<div class='week52'><h4>52-week position</h4>"
                   f"<div class='w52row'><span>{_esc(fmt.price(w.get('low')))}</span>"
                   f"{_bar(w.get('position'))}"
                   f"<span>{_esc(fmt.price(w.get('high')))}</span></div>"
                   f"<p class='muted'>Current {_esc(fmt.price(w.get('current')))} · "
                   f"{_esc(w.get('position_str'))} of the range</p></div>")
    if kf.get("next_earnings_date"):
        out.append(f"<p class='nextearn'>Next earnings date: "
                   f"<strong>{_esc(kf['next_earnings_date'])}</strong></p>")
    out += _render_earnings(rep.get("earnings") or {})
    out += _render_valuation_history(rep.get("valuation_history") or {})
    out += _render_technicals(rep.get("technicals") or {})
    out += _render_dividends_ownership(rep)
    out.append("</section>")
    return out


def _render_earnings(e: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Earnings</h3>"]
    if not e.get("available"):
        out.append(_note(e.get("note") or "Earnings history is unavailable."))
        return out
    out.append(_mini_bars("Revenue (5y)", e.get("revenue_series") or []))
    out.append(_mini_bars("Diluted EPS (5y)", e.get("eps_series") or []))
    surprises = e.get("surprises") or []
    if surprises:
        out.append("<table class='surprises zebra'><thead><tr><th class='txt'>Period</th>"
                   "<th>Actual</th><th>Estimate</th><th>Surprise</th></tr></thead><tbody>")
        for s in surprises:
            out.append(f"<tr><td class='txt'>{_esc(s.get('date'))}</td>"
                       f"<td class='num'>{_esc(fmt.num(s.get('actual')))}</td>"
                       f"<td class='num'>{_esc(fmt.num(s.get('estimated')))}</td>"
                       f"<td class='num'>{_esc(fmt.pct(s.get('surprise_pct'), signed=True))}</td></tr>")
        out.append("</tbody></table>")
    elif e.get("surprises_note"):
        out.append(_note(e.get("surprises_note")))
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
        bars += (f"<div class='mb'><div class='mbbar' style='height:{_css_len(h, 'px')}'></div>"
                 f"<div class='mblab'>{_esc(str(s.get('date'))[:4])}</div></div>")
    return f"<div class='minibars'><h4>{_esc(title)}</h4><div class='mbrow'>{bars}</div></div>"


def _render_valuation_history(vh: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Valuation versus its own history</h3>"]
    if not vh.get("available"):
        out.append(_note(vh.get("note") or ""))
    else:
        out.append(f"<p>{_esc(vh.get('summary'))}</p>")
    return out


def _render_technicals(t: Mapping[str, Any]) -> list[str]:
    out = ["<h3>Technical indicators</h3>"]
    if not t.get("available"):
        out.append(_note("Insufficient price history for technical indicators."))
        return out
    strip = [("Price", fmt.price(t.get("price"))), ("50-day average", fmt.price(t.get("sma50"))),
             ("200-day average", fmt.price(t.get("sma200"))),
             ("RSI (14-day)", fmt.num(t.get("rsi14"), 0)),
             ("12-1 momentum", fmt.pct(t.get("momentum_12_1"), signed=True)),
             ("Annualized volatility", fmt.pct(t.get("volatility_annual")))]
    shown = [(label, value) for label, value in strip if value != fmt.NA]
    if shown:
        out.append("<div class='figgrid'>" + "".join(
            f"<div class='fig'><span class='figl'>{_esc(l)}</span>"
            f"<span class='figv'>{_esc(v)}</span></div>" for l, v in shown) + "</div>")
    for s in t.get("sentences") or []:
        out.append(f"<p class='tech'>{_esc(s)}</p>")
    out.append(_note(t.get("note") or ""))
    return out


def _render_dividends_ownership(rep: Mapping[str, Any]) -> list[str]:
    div, own = rep.get("dividends") or {}, rep.get("ownership") or {}
    ins, inst = own.get("insider") or {}, own.get("institutional") or {}
    out = ["<h3>Dividends &amp; ownership</h3>"]
    if div.get("summary"):
        out.append(f"<p>{_esc(div.get('summary'))}</p>")
    if ins.get("available"):
        out.append(f"<p>{_esc(ins.get('summary'))} "
                   f"<span class='muted'>{_esc(ins.get('note'))}</span></p>")
    if inst.get("available"):
        out.append(f"<p>{_esc(inst.get('summary'))} "
                   f"<span class='muted'>{_esc(inst.get('note'))}</span></p>")
    if not ins.get("available") and not inst.get("available"):
        out.append(_note("Insider and institutional ownership figures require a "
                         "data provider and are unavailable here."))
    return out


# --- appendix -----------------------------------------------------------------


def _render_provenance(rep: Mapping[str, Any]) -> list[str]:
    prov = rep.get("provenance") or []
    out = ["<section class='provenance'>", "<h2>Provenance &amp; methodology</h2>",
           "<table class='prov zebra'><thead><tr><th class='txt'>Block</th>"
           "<th class='txt'>Source</th><th class='txt'>As of</th>"
           "<th class='txt'>Method / formula</th></tr></thead><tbody>"]
    for p in prov:
        out.append(f"<tr><td class='txt'>{_esc(p['block'])}</td>"
                   f"<td class='txt'>{_esc(p['source'])}</td>"
                   f"<td class='txt'>{_esc(p.get('as_of'))}</td>"
                   f"<td class='txt'>{_esc(p['formula'])}</td></tr>")
    out.append("</tbody></table>")
    if (rep.get("news") or {}).get("enabled"):
        out.append(_note(NEWS_METHODOLOGY))
    for cav in rep.get("caveats") or []:
        out.append(_note(cav))
    out.append("</section>")
    return out


def _render_glossary(rep: Mapping[str, Any]) -> list[str]:
    entries = rep.get("glossary") or []
    if not entries:
        return []
    out = ["<section class='glossary'>", "<h2>Glossary</h2>",
           _intro("Defines only the terms this report actually uses."),
           "<dl>"]
    for e in entries:
        out.append(f"<dt data-term='{_esc(e['key'])}'>{_esc(e['term'])}</dt>"
                   f"<dd>{_esc(e['definition'])}</dd>")
    out.append("</dl></section>")
    return out


# --- stylesheet layered on top of the shared report CSS ----------------------

_STOCK_CSS = """
/* --- identity ------------------------------------------------------------ */
.identity .idrow{display:flex;gap:18px;align-items:flex-start}
.identity .logo{width:64px;height:64px;border-radius:12px;object-fit:contain;
  background:#fff;border:1px solid var(--rule);flex:0 0 auto}
.identity .logo.mono{border:none}
.identity h1{margin:0 0 4px 0;font-size:23px;line-height:1.2}
.identity .ticker{color:var(--muted);font-weight:600;font-size:15px;
  letter-spacing:.04em;vertical-align:.12em}
.identity .identity-line{margin:2px 0;font-weight:500;color:var(--ink)}
.identity .descr{margin:6px 0 0;color:#334;max-width:74ch}
.identity .attn,.identity .nominative,.cnt,.fignote{color:#889;font-size:11px}
.idmeta{margin:8px 0 0}
.chip{display:inline-block;background:var(--panel);border:1px solid var(--rule);
  border-radius:11px;padding:1px 9px;margin:0 6px 0 0;font-size:11.5px;color:var(--muted)}

/* --- page-1 snapshot band ------------------------------------------------ */
.snapshot{margin:18px 0 6px}
.statrow{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px}
.stat{border:1px solid var(--rule);border-radius:8px;padding:11px 14px;background:#fff}
.statl{display:block;font-size:11px;color:var(--muted);text-transform:uppercase;
  letter-spacing:.05em}
.statv{display:block;font-size:25px;font-weight:600;line-height:1.25;margin-top:3px;
  font-variant-numeric:tabular-nums}
.statc{display:block;font-size:11.5px;color:var(--muted);margin-top:2px}

/* --- confidence line ----------------------------------------------------- */
.dataquality{border:1px solid var(--rule);border-radius:6px;background:var(--panel);
  padding:7px 12px;margin:14px 0 4px;font-size:12px;color:var(--muted)}
.dataquality.confidence-warn{border-left:3px solid var(--warn-edge);background:var(--warn-bg)}
.dql{font-weight:600;color:var(--ink);text-transform:uppercase;font-size:10px;
  letter-spacing:.07em;margin-right:6px}

/* --- collapsed-block notes ---------------------------------------------- */
.thin-note{color:var(--muted);font-size:12px;margin:8px 0;padding-left:10px;
  border-left:2px solid var(--rule);max-width:88ch}
.section-intro{color:var(--muted);font-size:12px;margin:4px 0 8px;max-width:88ch;
  break-after:avoid;page-break-after:avoid}
.degraded{color:#8a5a00;background:var(--warn-bg);border-left:3px solid var(--warn-edge);
  padding:6px 10px;margin:6px 0;font-size:12px}

/* --- tables -------------------------------------------------------------- */
.zebra tbody tr:nth-child(even) td{background:#fafbfd}
.zebra tbody tr:hover td{background:#eef3fb}
td.na{color:#9aa2ad}
.dims td.raw{font-size:11.5px;color:#445;white-space:normal}
.peers th,.peers td{white-space:normal}
.prov td{white-space:normal;font-size:11.5px}
.status{font-weight:600}
tr.st-met .status{color:var(--pos)}
tr.st-not_met .status{color:var(--neg)}
tr.stna .status,tr.st-na .status{color:#889}
.adr{font-size:9px;background:#eef;padding:0 3px;border-radius:3px;color:#556}

/* --- figures ------------------------------------------------------------- */
.figgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:4px 18px;margin:8px 0}
.fig{display:flex;justify-content:space-between;gap:10px;border-bottom:1px dotted #dde;padding:3px 0}
.figl{color:#556}
.figv{font-variant-numeric:tabular-nums;font-weight:500;text-align:right}
.figv.na{color:#9aa2ad;font-weight:400}
.kv{display:flex;justify-content:space-between;font-size:12px}
.kv .kvv{font-variant-numeric:tabular-nums}
.relgrid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:10px 0}
.relcard{border:1px solid var(--rule);border-radius:6px;padding:9px 12px}
.relcard h4{margin:0 0 5px 0;font-size:12px;color:var(--accent)}
.posbar{position:relative;flex:1;height:8px;background:#eef;border-radius:4px;margin:0 10px}
.posfill{position:absolute;left:0;top:0;height:8px;background:#cdd6f5;border-radius:4px}
.posdot{position:absolute;top:-2px;width:4px;height:12px;background:#334;border-radius:2px;
  transform:translateX(-2px)}
.w52row{display:flex;align-items:center;font-size:12px;font-variant-numeric:tabular-nums}
.minibars .mbrow{display:flex;gap:9px;align-items:flex-end;height:52px}
.mb{display:flex;flex-direction:column;align-items:center;justify-content:flex-end}
.mbbar{width:22px;background:#7c93d8;border-radius:2px 2px 0 0}
.mblab{font-size:10px;color:#667;margin-top:2px}
.peers .ownrow td{background:#f1f5ff;font-weight:600}
.peers .medrow td{border-top:2px solid #ccd;font-weight:600}
.glossary dt{font-weight:600;margin-top:6px}
.glossary dd{margin:0 0 4px 0;color:#334;font-size:12px}
.tech{margin:2px 0}
.headline{font-size:15px;font-weight:600;margin:6px 0 2px}

/* --- print --------------------------------------------------------------- */
@media print{
  /* Keep a heading with what it introduces: the checklist heading and its
     intro used to end a page with the table starting on the next one. */
  h2,h3,h4{break-after:avoid;page-break-after:avoid}
  .section-intro,.headline{break-after:avoid;page-break-after:avoid}
  .snapshot,.dataquality,.stat,.relcard,.week52,.minibars,.thin-note{
    break-inside:avoid;page-break-inside:avoid}
  section{break-inside:auto}
  /* A chart is never split, so an over-tall one bounces to the next page and
     leaves the current one half empty. Capping the printed height lets two or
     three share a page instead of each claiming most of one. */
  img.chart{max-height:66mm;width:auto;max-width:100%}
  .figblock{break-inside:avoid;page-break-inside:avoid}
  /* No forced page breaks anywhere: every break is decided by what fits. The
     old layout hard-broke between sections and produced pages with a few
     hundred characters on them. The glossary keeps its heading with its first
     entries instead of claiming a page of its own. */
  .glossary dt{break-after:avoid;page-break-after:avoid}
  .glossary dt,.glossary dd{break-inside:avoid;page-break-inside:avoid}
  .statv{font-size:20px}
}
"""


#: Characters allowed in the running-header string. An ALLOWLIST, not an escape
#: routine: this text lands inside a CSS ``content:`` string in a <style> block,
#: where HTML escaping does nothing — `&lt;` is not a character reference in CSS
#: — so a provider-supplied company name must be reduced to inert characters
#: rather than encoded. Anything else (including `<`, `>`, `"`, `\`, newlines)
#: is dropped (T3).
_HEADER_SAFE = re.compile(r"[^A-Za-z0-9 .,&()\-–—'/+]")


def _css_string(text: str, limit: int = 80) -> str:
    """A provider string reduced to characters that are inert inside CSS."""
    cleaned = _HEADER_SAFE.sub("", str(text or "")).strip()
    cleaned = _WS_RE.sub(" ", cleaned)
    return cleaned[:limit].strip()


_WS_RE = re.compile(r"\s+")


def _page_css(symbol: str, name: str) -> str:
    """This document's ``@page`` rule: running header and page numbers (§2.6).

    Kept per-report rather than in the shared stylesheet because the running
    header names the security. The counters are CSS-generated, so they stay
    correct however the content repaginates.
    """
    safe_symbol = _css_string(symbol, 12) or "Stock"
    safe_name = _css_string(name)
    header = f"{safe_name} ({safe_symbol})" if safe_name and safe_name != safe_symbol \
        else safe_symbol
    return (
        "@page{margin:15mm 14mm 17mm;"
        f'@top-left{{content:"{header} — stock report";font-size:8.5pt;color:#5a6472}}'
        '@bottom-right{content:"Page " counter(page) " of " counter(pages);'
        "font-size:8.5pt;color:#5a6472}"
        "}"
    )


def render_stock_html(rep: Mapping[str, Any]) -> str:
    """Assemble the full self-contained HTML document for a stock report.

    Section order is the §2.2 hierarchy: who this is, what it costs and what
    analysts think, what changed, how much to trust it — then the analysis, and
    the reference appendix last.
    """
    symbol = _esc(rep.get("symbol"))
    name = (rep.get("data") or {}).get("name") or rep.get("symbol")
    parts: list[str] = [
        f"<style>{REPORT_CSS}{_STOCK_CSS}{NEWS_CSS}"
        f"{_page_css(str(rep.get('symbol')), str(name))}</style>",
        "<div class='page'>",
    ]
    parts += _render_identity(rep)
    parts += _render_snapshot(rep)
    parts += _render_confidence(rep)
    parts += _render_disclaimer(rep)
    parts += _render_global_eval(rep)
    parts += _render_key_points(rep)
    parts += _render_checklist_changes(rep)
    parts += _render_comparison(rep)
    parts += _render_five_year(rep)
    parts += _render_key_figures(rep)
    parts += render_news(rep.get("news"))
    parts += _render_provenance(rep)
    parts += _render_glossary(rep)
    parts.append(f"<footer>{_esc(DISCLAIMER)}<br>Per-stock report for {_esc(name)} "
                 f"({symbol}), generated {_esc(rep.get('generated_at'))}.</footer></div>")
    body = "".join(parts)
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f"<title>{symbol} stock report</title>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"</head><body>{body}</body></html>\n")
