"""HTML export (§13.3): single self-contained file, inline CSS, NO CDN links.
Same content as the rich table + summary + mandatory caveats."""
from __future__ import annotations

import html
from pathlib import Path

from spyglass.compute import coverage_warnings
from spyglass.models import FundReport
from spyglass.report.table import CAVEATS_TEMPLATE

_CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:2rem;color:#222}
table{border-collapse:collapse;margin:1rem 0;font-size:14px}
th,td{border:1px solid #ddd;padding:6px 10px;text-align:right}
th{background:#f4f4f4}td.l,th.l{text-align:left}
.pos{color:#0a7a2f;font-weight:600}.neg{color:#b3261e;font-weight:600}
.dim{color:#999}.warn{color:#9a6b00;background:#fff8e6}
.panel{border:1px solid #ccc;border-radius:6px;padding:12px 16px;max-width:720px;
       background:#fafafa;white-space:pre-line}
.caveats{border:2px solid #b3261e;border-radius:6px;padding:12px 16px;max-width:720px;
         color:#555;background:#fff5f5;white-space:pre-wrap;font-size:13px}
h2{margin-bottom:0}
"""


def _pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "—"
    return f"{x:+.1%}" if signed else f"{x:.1%}"


def _fund_html(rep: FundReport) -> str:
    rows_html = []
    for i, r in enumerate(rep.rows, 1):
        h = r.holding
        cls = ""
        if r.status == "not_equity":
            cells = [str(i), h.raw_symbol or "—", html.escape(h.name[:40]),
                     f"{h.weight:.2%}", f"[{h.asset_class}]", "—", "—", "—", "—", ""]
            cls = "dim"
        else:
            price = f"{r.quote.price:,.2f}" if r.quote else "—"
            tgt = f"{r.target.mean:,.2f}" if r.target else "—"
            analysts = str(r.target.n_analysts) if (r.target and r.target.n_analysts
                                                    is not None) else "—"
            src = r.target.provider if r.target else "—"
            up = _pct(r.upside_pct)
            flags = ",".join(r.flags)
            if r.status == "ok":
                if "low_confidence" in r.flags:
                    up += "†"
                    cls = "dim"
            elif r.status in ("suspect", "data_conflict"):
                up = f"⚠ {up}"
                flags = f"⚠ {r.flags[0] if r.flags else r.status}"
                cls = "warn"
            else:
                cls = "dim"
                flags = {"no_coverage": "no coverage", "resolution_failed": "unresolved",
                         "fetch_error": "fetch error"}[r.status]
                tgt, up, src = "—", "—", "—"
            cells = [str(i), h.raw_symbol or "?", html.escape(h.name[:40]),
                     f"{h.weight:.2%}", price, tgt, up, analysts, src, html.escape(flags)]
        if r.status == "ok" and r.upside_pct is not None and "†" not in cells[6]:
            cells[6] = (f'<span class="{"pos" if r.upside_pct >= 0 else "neg"}">'
                        f"{cells[6]}</span>")
        tds = "".join(
            f'<td class="l">{c}</td>' if j in (1, 2, 8, 9) else f"<td>{c}</td>"
            for j, c in enumerate(cells))
        rows_html.append(f'<tr class="{cls}">{tds}</tr>')

    as_of = rep.holdings_as_of.isoformat() if rep.holdings_as_of \
        else "unknown (Yahoo does not expose it)"
    cov_w = (rep.covered_weight / rep.top10_weight) if rep.top10_weight > 0 else 0.0
    if rep.covered_count == 0:
        upside_line = "<b>No analyst coverage on any holding — no aggregate upside exists.</b>"
    else:
        upside_line = (f"Weighted upside (covered): <b>{_pct(rep.weighted_upside_covered)}</b>"
                       f" &nbsp; Simple mean: <b>{_pct(rep.mean_upside_covered)}</b>")
    warns = coverage_warnings(rep) + rep.warnings
    warn_line = ("<br>Warnings: " + html.escape("; ".join(warns))) if warns else ""
    header = "".join(f'<th class="l">{c}</th>' if c in ("Ticker", "Name", "Src", "Flags")
                     else f"<th>{c}</th>"
                     for c in ("#", "Ticker", "Name", "Weight %", "Price", "Mean Tgt",
                               "Upside %", "Analysts", "Src", "Flags"))
    return f"""
<h2>{html.escape(rep.fund_symbol)} — {html.escape(rep.fund_name)} ({rep.fund_type})</h2>
<p class="dim">holdings as-of: {as_of} &nbsp;|&nbsp; generated {rep.generated_at:%Y-%m-%d %H:%M UTC}</p>
<table><thead><tr>{header}</tr></thead><tbody>{''.join(rows_html)}</tbody></table>
<div class="panel">{upside_line}
Coverage: targets for {rep.covered_count}/{rep.total_count} holdings = {cov_w:.1%} of top-{rep.total_count} weight
(top-{rep.total_count} = {rep.top10_weight:.1%} of the whole fund){warn_line}</div>
"""


def to_html(reports: list[FundReport]) -> str:
    outside = max(0.0, 1.0 - min((r.top10_weight for r in reports), default=0.35))
    caveats = html.escape(CAVEATS_TEMPLATE.format(outside_pct=outside))
    body = "".join(_fund_html(r) for r in reports)
    return (f"<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>SPYGLASS report</title><style>{_CSS}</style></head>"
            f"<body><h1>SPYGLASS</h1>{body}"
            f"<div class='caveats'>{caveats}</div></body></html>")


def write_html(reports: list[FundReport], path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_html(reports))
