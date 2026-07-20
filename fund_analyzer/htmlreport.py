"""Self-contained HTML report export (§7).

One file, zero external requests: inline CSS, the chart embedded as a
base64 PNG. The file must render from ``file://`` on a machine with no
internet and survive being forwarded by email — so no CDN fonts, no scripts,
no remote images, nothing but the bytes in the file.
"""

from __future__ import annotations

import base64
import html
from datetime import datetime, timezone
from typing import Any

_CSS = """
body { font-family: -apple-system, Segoe UI, Arial, sans-serif; margin: 2rem;
       background: #f7f7f8; color: #1c1e21; }
.wrap { max-width: 900px; margin: 0 auto; background: #fff; padding: 2rem;
        border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.12); }
h1 { font-size: 1.5rem; margin: 0 0 .25rem 0; }
.meta { color: #667; font-size: .9rem; margin-bottom: 1.25rem; }
.metrics { display: flex; gap: 2rem; flex-wrap: wrap; margin: 1rem 0; }
.metric b { font-size: 1.3rem; display: block; }
.metric span { color: #667; font-size: .8rem; }
.warn { background: #fff4e0; border-left: 4px solid #f0a83c; padding: .5rem .8rem;
        margin: .5rem 0; font-size: .92rem; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0; font-size: .9rem; }
th, td { padding: .35rem .6rem; border-bottom: 1px solid #e3e5e8; text-align: right; }
th:first-child, td:first-child { text-align: left; }
th { background: #f0f1f3; }
td.na { color: #99a; }
img.chart { max-width: 100%; height: auto; margin: 1rem 0; border-radius: 6px; }
.foot { color: #555; font-size: .85rem; border-top: 1px solid #e3e5e8;
        padding-top: 1rem; margin-top: 1.5rem; }
.legend { color: #667; font-size: .82rem; }
"""


def _fmt(value: float | None, kind: str) -> str:
    if value is None:
        return "n/a"
    if kind == "pct":
        return f"{value * 100.0:.2f}%"
    if kind == "upside":
        return f"{value * 100.0:+.1f}%"
    if kind == "move":
        return f"±{value * 100.0:.1f}%"
    return f"{value:,.2f}"


def _esc(text: Any) -> str:
    return html.escape(str(text))


def _signals_section(signals: dict[str, Any]) -> list[str]:
    """Signals & Methodology (§6): roll-up, weights, reconstructable rows."""
    from .core import SIGNALS_CAVEAT  # verbatim caveat, single source

    parts: list[str] = ['<div class="foot"><b>Signals &amp; Methodology</b><br>']
    rollup = signals.get("rollup") or {}
    if rollup.get("avg_percentile") is not None:
        parts.append(
            f"Fund roll-up: holdings screen on average in the "
            f"{rollup['avg_percentile']:.0f}th percentile on these signals "
            f"({_fmt(rollup.get('covered_weight'), 'pct')} of fund scored). "
        )
    parts.append(
        f"Tallies: {rollup.get('insider_buying_count', 0)} net insider buying · "
        f"{rollup.get('institutional_rising_count', 0)} rising institutional · "
        f"{rollup.get('bullish_consensus_count', 0)} bullish consensus.<br>"
    )
    weights = signals.get("weights") or {}
    parts.append(
        "Weight vector (config-editable): "
        + ", ".join(f"{k}={v:g}" for k, v in weights.items())
        + ".<br>"
    )
    parts.append(
        "Sources: analyst/insider/institutional/fundamentals via Financial "
        "Modeling Prep (TipRanks-partnership fields labeled inline); insider "
        "is Form-4 lagged; 13F is quarterly, lagged ~45 days (as-of dates in "
        "each row). Composite = renormalized weighted mean of AVAILABLE "
        "components; missing data shows as n/a, never imputed. Headline is "
        "each holding's percentile within this fund.<br>"
    )
    parts.append("</div><table><thead><tr>")
    for heading in ("Symbol", "Percentile (in fund)", "Composite", "Components (score × weight — raw inputs)"):
        parts.append(f"<th>{heading}</th>")
    parts.append("</tr></thead><tbody>")
    scores = signals.get("scores") or {}
    ordered = sorted(
        scores.values(),
        key=lambda s: (s.get("percentile") is None, -(s.get("percentile") or 0)),
    )
    for score in ordered:
        composite = score.get("composite")
        percentile = score.get("percentile")
        weights_used = score.get("weights_used") or {}
        component_bits = []
        for component in score.get("components") or []:
            key = component.get("key")
            if component.get("available") and component.get("score") is not None:
                component_bits.append(
                    f"{_esc(key)} {component['score']:+.2f}×{weights_used.get(key, 0):.0%}"
                )
            else:
                component_bits.append(f"{_esc(key)} n/a")
        pct_cell = f"<td>{percentile:.0f}</td>" if percentile is not None else '<td class="na">n/a</td>'
        comp_cell = f"<td>{composite:+.3f}</td>" if composite is not None else '<td class="na">n/a</td>'
        parts.append(
            f"<tr><td>{_esc(score.get('symbol'))}</td>{pct_cell}{comp_cell}"
            f"<td>{' · '.join(component_bits)}</td></tr>"
        )
    parts.append("</tbody></table>")
    parts.append(f'<div class="legend">{_esc(SIGNALS_CAVEAT)}</div>')
    return parts


def build_html_report(
    result: dict[str, Any],
    chart_png: bytes | None,
    active_mode: str = "analyst",
    caveat_footer: str = "",
) -> str:
    """Build the complete standalone HTML document as a string.

    ``result`` is the engine result dict; ``chart_png`` the current figure
    rendered to PNG bytes (150 dpi); ``caveat_footer`` the v1 footer caveat
    verbatim. The active mode's caveat is included from ``result['modes']``.
    """
    fund = _esc(result["fund"])
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    mode = (result.get("modes") or {}).get(active_mode) or {}
    mode_blend = mode.get("blended")
    directional = mode.get("directional", True)

    meta_bits = [f"Generated {generated}"]
    if result.get("holdings_as_of"):
        meta_bits.append(f"holdings as of {_esc(result['holdings_as_of'])}")
    if result.get("holdings_source"):
        meta_bits.append(_esc(result["holdings_source"]))
    if result.get("depth_desc"):
        meta_bits.append(_esc(result["depth_desc"]))

    blend_label = {
        "analyst": "Blended analyst upside",
        "valuation": "Sector-relative valuation",
        "implied_move": "Holdings-weighted implied move",
    }.get(active_mode, active_mode)
    blend_value = _fmt(mode_blend, "upside" if directional else "move")

    metrics = [
        (blend_value, blend_label),
        (_fmt(result.get("top_n_weight"), "pct"), "of fund analyzed"),
        (_fmt(result.get("coverage"), "pct"), "of fund with usable targets"),
    ]
    if result.get("effective_n") is not None:
        metrics.append(
            (
                f"≈ {result['effective_n']:.1f}",
                _esc(f"effective N ({result.get('effective_n_basis', '')})"),
            )
        )
    fund_move = result.get("fund_implied_move")
    if active_mode == "implied_move" and fund_move and fund_move.get("move") is not None:
        metrics.append(
            (
                _fmt(fund_move["move"], "move"),
                _esc(f"fund's own options by {fund_move.get('expiry')}"),
            )
        )

    parts: list[str] = []
    parts.append(f"<style>{_CSS}</style>")
    parts.append('<div class="wrap">')
    parts.append(f"<h1>{fund} — fund upside report</h1>")
    parts.append(f'<div class="meta">{" · ".join(meta_bits)}</div>')

    parts.append('<div class="metrics">')
    for value, label in metrics:
        parts.append(f'<div class="metric"><b>{value}</b><span>{label}</span></div>')
    parts.append("</div>")

    for warning in result.get("warnings") or []:
        parts.append(f'<div class="warn">⚠ {_esc(warning)}</div>')

    parts.append("<table><thead><tr>")
    for heading in ("Symbol", "Weight", "Price", "Target", "Upside", "Flags"):
        parts.append(f"<th>{heading}</th>")
    parts.append("</tr></thead><tbody>")
    rows_ext = result.get("rows_ext") or []
    for row in rows_ext:
        upside = row.get("upside")
        flags = " ".join(_flag_glyphs(upside, row.get("flags") or []))
        cells = [
            f"<td>{_esc(row['symbol'])}</td>",
            f"<td>{_fmt(row.get('weight'), 'pct')}</td>",
            _td(row.get("price"), "num"),
            _td(row.get("target"), "num"),
            _td(upside, "upside"),
            f"<td>{_esc(flags)}</td>",
        ]
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</tbody></table>")
    parts.append(
        '<div class="legend">• no target (excluded from blend) · † fewer than '
        "3 analysts · ! suspect target/price ratio (excluded) · ~ wide analyst "
        "disagreement</div>"
    )

    if chart_png:
        encoded = base64.b64encode(chart_png).decode("ascii")
        parts.append(
            f'<img class="chart" alt="chart" src="data:image/png;base64,{encoded}">'
        )

    signals = result.get("signals")
    if signals and signals.get("available"):
        parts.extend(_signals_section(signals))

    parts.append('<div class="foot"><b>Methodology &amp; caveats</b><br>')
    if mode.get("caveat"):
        parts.append(f"{_esc(mode['caveat'])}<br>")
    if caveat_footer:
        parts.append(f"{_esc(caveat_footer)}<br>")
    parts.append("Print to PDF from your browser if a PDF is needed.</div>")
    parts.append("</div>")

    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{fund} upside report</title></head><body>"
        + "".join(parts)
        + "</body></html>\n"
    )


def _td(value: float | None, kind: str) -> str:
    if value is None:
        return '<td class="na">—</td>'
    return f"<td>{_fmt(value, kind)}</td>"


def _flag_glyphs(upside: float | None, flags: list[str]) -> list[str]:
    glyphs = []
    if upside is None:
        glyphs.append("•")
    for flag, glyph in (
        ("few-analysts", "†"),
        ("suspect", "!"),
        ("wide-dispersion", "~"),
    ):
        if flag in flags:
            glyphs.append(glyph)
    return glyphs


def write_html_report(
    path: str,
    result: dict[str, Any],
    chart_png: bytes | None,
    active_mode: str = "analyst",
    caveat_footer: str = "",
) -> None:
    """Write the standalone report to ``path`` (UTF-8)."""
    document = build_html_report(result, chart_png, active_mode, caveat_footer)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(document)


def default_report_name(fund: str) -> str:
    """Default filename: ``{FUND}_{date}_report.html``."""
    return f"{fund}_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}_report.html"
