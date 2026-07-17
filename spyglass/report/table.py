"""Human-readable report: rich table + summary panel + MANDATORY caveats (§13).

The coverage lines are rendered inside the same panel as the upside lines and
cannot be separated (§1.3). The caveats footer renders verbatim on every
human-readable output and must not be weakened or hidden (§1.7).
"""
from __future__ import annotations

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from spyglass.compute import coverage_warnings
from spyglass.models import FundReport, HoldingRow

CAVEATS_TEMPLATE = """Caveats — read before acting on these numbers
• "Upside" = distance to analyst consensus price targets (~12-month opinions).
  Analyst targets are historically optimistic and lag price moves.
• Upside is NOT expected return, and per-holding upside says nothing about
  the ~{outside_pct:.0%} of this fund outside its top holdings.
• Coverage is partial: uncovered holdings are excluded from the weighted
  figure, which is renormalized over covered weight only.
• Holdings data lags — funds disclose periodically; Yahoo's as-of dates are
  often unavailable.
• Data via Yahoo Finance's unofficial endpoints (and optional providers);
  values can be wrong, stale, or missing.
• Informational only. Not investment advice."""


def _fmt_pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "—"
    return f"{x:+.1%}" if signed else f"{x:.1%}"


def _row_cells(i: int, r: HoldingRow) -> tuple[list[str], str | None]:
    """Return the cell strings + a rich style for the whole row (or None)."""
    h = r.holding
    name = (h.name or "")[:28]
    weight = f"{h.weight:.2%}"
    flags = ",".join(r.flags)
    if r.status == "not_equity":
        return ([str(i), h.raw_symbol or "—", name, weight,
                 f"[{h.asset_class}]", "—", "—", "—", "—", flags], "dim")
    price = f"{r.quote.price:,.2f}" if r.quote else "—"
    tgt = f"{r.target.mean:,.2f}" if r.target else "—"
    analysts = str(r.target.n_analysts) if (r.target and r.target.n_analysts is not None) else "—"
    src = r.target.provider if r.target else "—"
    up = _fmt_pct(r.upside_pct)
    if r.status == "ok":
        style = None
        if "low_confidence" in r.flags:
            up += "†"
            style = "dim"
        cells = [str(i), h.raw_symbol or "?", name, weight, price, tgt, up, analysts, src, flags]
        return cells, style
    if r.status in ("suspect", "data_conflict"):
        reason = r.flags[0] if r.flags else r.status
        return ([str(i), h.raw_symbol or "?", name, weight, price, tgt,
                 f"⚠ {up}", analysts, src, f"⚠ {reason}"], "yellow")
    # no_coverage / resolution_failed / fetch_error
    label = {"no_coverage": "no coverage", "resolution_failed": "unresolved",
             "fetch_error": "fetch error"}[r.status]
    return ([str(i), h.raw_symbol or "?", name, weight, price, "—", "—",
             analysts, "—", label], "dim")


def render_fund(report: FundReport, console: Console) -> None:
    table = Table(title=f"{report.fund_symbol} — top {report.total_count} holdings",
                  header_style="bold")
    for col, justify in (("#", "right"), ("Ticker", "left"), ("Name", "left"),
                         ("Weight %", "right"), ("Price", "right"), ("Mean Tgt", "right"),
                         ("Upside %", "right"), ("Analysts", "right"), ("Src", "left"),
                         ("Flags", "left")):
        table.add_column(col, justify=justify)
    for i, r in enumerate(report.rows, 1):
        cells, style = _row_cells(i, r)
        if r.status == "ok" and style is None and r.upside_pct is not None:
            cells[6] = f"[green]{cells[6]}[/green]" if r.upside_pct >= 0 \
                else f"[red]{cells[6]}[/red]"
        table.add_row(*cells, style=style)
    console.print(table)

    # ---- summary panel: upside + coverage are INSEPARABLE (§1.3) ----
    as_of = (report.holdings_as_of.isoformat() if report.holdings_as_of
             else "unknown (Yahoo does not expose it)")
    lines = Text()
    lines.append(f"{report.fund_symbol} — {report.fund_name} ({report.fund_type})   ",
                 style="bold")
    lines.append(f"holdings as-of: {as_of}\n")
    warn_lines = coverage_warnings(report) + report.warnings
    if report.covered_count == 0:
        lines.append("No analyst coverage on any holding — no aggregate upside exists.\n",
                     style="bold red")
    else:
        lines.append(f"Weighted upside (covered): {_fmt_pct(report.weighted_upside_covered)}"
                     f"      Simple mean: {_fmt_pct(report.mean_upside_covered)}\n")
    cov_w = (report.covered_weight / report.top10_weight) if report.top10_weight > 0 else 0.0
    lines.append(f"Coverage: targets for {report.covered_count}/{report.total_count} holdings "
                 f"= {cov_w:.1%} of top-{report.total_count} weight\n")
    lines.append(f"          (top-{report.total_count} = {report.top10_weight:.1%} "
                 f"of the whole fund)\n")
    if warn_lines:
        lines.append("Warnings: " + "; ".join(warn_lines), style="yellow")
    console.print(Panel(lines, expand=False))


def render_caveats(reports: list[FundReport], console: Console) -> None:
    """Mandatory footer (§13.4). '~65%' adjusts dynamically per fund set."""
    if reports:
        outside = max(0.0, 1.0 - min(r.top10_weight for r in reports))
    else:
        outside = 0.65
    console.print(Panel(Text(CAVEATS_TEMPLATE.format(outside_pct=outside), style="dim"),
                        title="Caveats", border_style="red", expand=False))


def render(reports: list[FundReport], console: Console | None = None) -> None:
    console = console or Console()
    for rep in reports:
        render_fund(rep, console)
    render_caveats(reports, console)


def render_overlap(overlaps: list[dict], fund_symbols: list[str],
                   console: Console) -> None:
    """Compare mode: symbols held by 2+ funds, per-fund weight + combined weight."""
    if not overlaps:
        console.print(Panel("No overlapping top holdings between these funds.",
                            title="Overlap", expand=False))
        return
    table = Table(title="Overlapping top holdings", header_style="bold")
    table.add_column("Ticker")
    table.add_column("Name")
    for f in fund_symbols:
        table.add_column(f"in {f}", justify="right")
    table.add_column("Combined wt", justify="right")
    for o in overlaps:
        cells = [o["symbol"], (o["name"] or "")[:28]]
        for f in fund_symbols:
            w = o["funds"].get(f)
            cells.append(f"{w:.2%}" if w is not None else "—")
        cells.append(f"{o['combined']:.2%}")
        table.add_row(*cells)
    console.print(table)
