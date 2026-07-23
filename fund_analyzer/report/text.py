"""Rendering and export: plain-text table, JSON, and CSV.

Pure presentation — consumes a :class:`~fund_analyzer.core.FundReport`,
performs no network I/O, and imports nothing provider-specific.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import (
    DISPERSION_THRESHOLD,
    FLAG_FEW_ANALYSTS,
    FLAG_SUSPECT,
    FLAG_TARGETS_DISAGREE,
    FLAG_WIDE_DISPERSION,
    SANITY_RATIO_MAX,
    SANITY_RATIO_MIN,
    FundReport,
    HoldingRow,
)

#: Fixed staleness note used when the provider exposes no as-of date.
STALENESS_NOTE = (
    "Holdings are as reported by the data provider and may lag by weeks or months."
)

DISCLAIMER = (
    "Upside is blended sell-side analyst consensus (~12-month horizon). "
    "It is a screening signal, not a valuation and not investment advice."
)

FOOTNOTE_FEW_ANALYSTS = "† fewer than 3 analysts — low-confidence target"
FOOTNOTE_SUSPECT = (
    f"! target/price ratio outside [{SANITY_RATIO_MIN}, {SANITY_RATIO_MAX}] — "
    "suspect data (stale split/bad feed), excluded from the blend"
)
FOOTNOTE_DISPERSION = (
    f"~ analyst high−low spread > {DISPERSION_THRESHOLD:.0%} of target — "
    "wide analyst disagreement, low-conviction target"
)
FOOTNOTE_TARGETS_DISAGREE = (
    "‡ FMP and Yahoo consensus targets diverge by more than 10% of price — "
    "data sources disagree; treat this target with caution"
)

_HEADERS = ("Symbol", "Weight %", "Price", "Target", "Upside %", "Flags")


def _row_flags(row: HoldingRow) -> str:
    """Display markers: ``†`` low coverage, ``!`` suspect, ``~`` dispersion,
    ``‡`` cross-source target disagreement."""
    marks = ""
    if FLAG_FEW_ANALYSTS in row.quote.flags:
        marks += "†"
    if FLAG_SUSPECT in row.quote.flags:
        marks += "!"
    if FLAG_WIDE_DISPERSION in row.quote.flags:
        marks += "~"
    if FLAG_TARGETS_DISAGREE in row.quote.flags:
        marks += "‡"
    return marks


def _row_reason(row: HoldingRow) -> str:
    """Short human reason shown for rows with no usable upside."""
    quote = row.quote
    if quote.error is not None:
        return "fetch failed"
    if quote.quote_type is None:
        return "unresolved"
    if quote.quote_type != "EQUITY":
        return f"non-equity ({quote.quote_type.lower()})"
    if quote.price is None:
        return "no price"
    if quote.target is None:
        return "no target"
    return ""


def _fmt_money(value: float | None) -> str:
    return f"{value:,.2f}" if value is not None else "—"


def _fmt_upside(value: float | None) -> str:
    return f"{value * 100.0:+.1f}%" if value is not None else "n/a"


def _fmt_pct(fraction: float) -> str:
    return f"{fraction * 100.0:.1f}%"


def render_table(report: FundReport) -> str:
    """Render the per-holding table, sorted by weight descending."""
    rows = sorted(report.rows, key=lambda r: r.holding.weight, reverse=True)
    body: list[tuple[str, ...]] = []
    for row in rows:
        flags = _row_flags(row)
        reason = "" if row.quote.upside is not None else _row_reason(row)
        body.append(
            (
                row.holding.symbol or "(blank)",
                _fmt_pct(row.holding.weight),
                _fmt_money(row.quote.price),
                _fmt_money(row.quote.target),
                _fmt_upside(row.quote.upside),
                " ".join(part for part in (flags, reason) if part),
            )
        )
    widths = [
        max(len(_HEADERS[i]), *(len(r[i]) for r in body)) if body else len(_HEADERS[i])
        for i in range(len(_HEADERS))
    ]

    def fmt_line(cells: tuple[str, ...]) -> str:
        # Symbol and Flags left-justified, numeric columns right-justified.
        parts = [cells[0].ljust(widths[0])]
        parts.extend(cells[i].rjust(widths[i]) for i in range(1, len(cells) - 1))
        parts.append(cells[-1].ljust(widths[-1]))
        return "  ".join(parts).rstrip()

    lines = [fmt_line(_HEADERS), fmt_line(tuple("-" * w for w in widths))]
    lines.extend(fmt_line(r) for r in body)
    return "\n".join(lines)


def _stat_line(report: FundReport) -> str:
    """Which target statistic(s) produced the report's targets."""
    stats = report.target_stats_used
    if not stats:
        return "Target statistic: none available."
    if stats == ["median"]:
        return "Target statistic: median analyst price target."
    if stats == ["mean"]:
        return "Target statistic: mean analyst price target (median unavailable)."
    return "Target statistic: median where available, mean otherwise."


def render_mode_block(report: FundReport, mode_key: str) -> list[str]:
    """Extra section for a non-analyst mode: per-holding values + blend."""
    mode = report.modes.get(mode_key)
    if mode is None:
        return [f"Mode '{mode_key}' unavailable for this run."]
    titles = {
        "valuation": "Valuation vs sector peers (cheap > 0, rich < 0)",
        "implied_move": "Options-implied expected move (±, magnitude only)",
    }
    lines = [f"{titles.get(mode_key, mode_key)}:"]
    rows = sorted(report.rows, key=lambda r: r.holding.weight, reverse=True)
    for row in rows:
        value = mode.per_holding.get(row.holding.symbol)
        if value is None:
            rendered = "n/a"
        elif mode.directional:
            rendered = f"{value * 100.0:+.1f}%"
        else:
            rendered = f"±{value * 100.0:.1f}%"
            expiry = (mode.extra.get("horizons") or {}).get(row.holding.symbol)
            if expiry:
                rendered += f" by {expiry}"
        lines.append(f"  {row.holding.symbol:<8} {_fmt_pct(row.holding.weight):>7}  {rendered}")
    if mode.blended is not None:
        blended = (
            f"{mode.blended * 100.0:+.1f}%" if mode.directional else f"±{mode.blended * 100.0:.1f}%"
        )
        lines.append(
            f"  Blended ({_fmt_pct(mode.covered_weight)} of fund covered): {blended}"
        )
    else:
        lines.append("  Blended: n/a (no covered holdings for this mode)")
    if mode_key == "implied_move" and report.fund_implied_move is not None:
        move, expiry = report.fund_implied_move
        lines.append(
            f"  Fund's own options imply ±{move * 100.0:.1f}% by {expiry}; "
            "the gap vs the holdings-weighted figure reflects correlation < 1."
        )
    return lines


def render_report(report: FundReport, mode: str = "analyst") -> str:
    """Render the full plain-text report: table, blend, coverage, caveats.

    ``mode`` selects the §5 upside mode surfaced beyond the analyst table;
    the active mode's caveat text is carried verbatim into the footer.
    """
    lines: list[str] = []
    fund_kind = f" ({report.fund_quote_type})" if report.fund_quote_type else ""
    lines.append(
        f"{report.fund}{fund_kind} — top {len(report.rows)} holdings, "
        "analyst-target upside"
    )
    lines.append("")

    for warning in report.warnings:
        lines.append(f"⚠  {warning}")
    if report.warnings:
        lines.append("")

    lines.append(render_table(report))
    lines.append("")

    lines.append(
        "Blended upside (weight-rescaled over covered holdings): "
        f"{_fmt_upside(report.blended_upside)}"
    )
    if report.blended_low is not None and report.blended_high is not None:
        range_note = ""
        if report.range_weight < report.covered_weight:
            range_note = (
                f" (over {_fmt_pct(report.range_weight)} of the fund with "
                "low/high targets)"
            )
        lines.append(
            "Blended analyst range (low … high): "
            f"{_fmt_upside(report.blended_low)} … {_fmt_upside(report.blended_high)}"
            f"{range_note}"
        )
    lines.append("")

    if mode != "analyst":
        lines.extend(render_mode_block(report, mode))
        lines.append("")

    lines.append("Holdings source:")
    source_bits = [report.holdings_source]
    if report.holdings_full and report.total_holdings_count:
        source_bits.append(f"{report.total_holdings_count} positions in file")
    if report.holdings_as_of:
        source_bits.append(f"as of {report.holdings_as_of}")
    lines.append("  " + " · ".join(source_bits))
    if report.depth_desc:
        depth_line = f"  Analyzed: {report.depth_desc}"
        if report.holdings_full and report.unanalyzed_tail is not None:
            depth_line += f" · unanalyzed tail: {_fmt_pct(report.unanalyzed_tail)} of fund"
        lines.append(depth_line)
    lines.append("")

    lines.append("Coverage:")
    lines.append(
        f"  Top {len(report.rows)} holdings represent "
        f"{_fmt_pct(report.top_n_weight)} of {report.fund}; the remaining "
        f"{_fmt_pct(max(0.0, 1.0 - report.top_n_weight))} of the fund is not "
        "analyzed."
    )
    coverage = report.coverage_of_top_n
    lines.append(
        "  Holdings with usable targets cover "
        f"{_fmt_pct(report.covered_weight)} of the fund = "
        f"{_fmt_pct(coverage) if coverage is not None else 'n/a'} of top-"
        f"{len(report.rows)} weight."
    )
    if report.hhi is not None and report.effective_n is not None:
        lines.append(
            f"  Concentration: HHI {report.hhi:.4f} · effective N ≈ "
            f"{report.effective_n:.1f} ({report.effective_n_basis})."
        )
    lines.append("")

    footnotes = []
    if any(FLAG_FEW_ANALYSTS in r.quote.flags for r in report.rows):
        footnotes.append(f"  {FOOTNOTE_FEW_ANALYSTS}")
    if any(FLAG_SUSPECT in r.quote.flags for r in report.rows):
        footnotes.append(f"  {FOOTNOTE_SUSPECT}")
    if any(FLAG_WIDE_DISPERSION in r.quote.flags for r in report.rows):
        footnotes.append(f"  {FOOTNOTE_DISPERSION}")
    if any(FLAG_TARGETS_DISAGREE in r.quote.flags for r in report.rows):
        footnotes.append(f"  {FOOTNOTE_TARGETS_DISAGREE}")
    if footnotes:
        lines.append("Flags:")
        lines.extend(footnotes)
        lines.append("")

    lines.append("Caveats:")
    active = report.modes.get(mode)
    if active is not None and mode != "analyst":
        lines.append(f"  • {active.caveat}")
    lines.append(f"  • {DISCLAIMER}")
    if report.holdings_as_of:
        lines.append(f"  • Holdings as of {report.holdings_as_of}.")
    else:
        lines.append(f"  • {STALENESS_NOTE}")
    lines.append(f"  • {_stat_line(report)}")
    return "\n".join(lines)


def render_overlap(overlap: dict[str, Any], max_rows: int = 25) -> str:
    """Plain-text overlap report for the CLI (§2.5) — same content as the tab."""
    a, b = overlap["fund_a"], overlap["fund_b"]
    lines = [
        f"{a} and {b} share {_fmt_pct(overlap['weighted_overlap'])} of portfolio "
        f"weight across {overlap['n_shared']} common holdings.",
        "",
        f"  {a}: {overlap['source_a']}"
        + (f", as of {overlap['as_of_a']}" if overlap.get("as_of_a") else ""),
        f"  {b}: {overlap['source_b']}"
        + (f", as_of {overlap['as_of_b']}".replace("as_of", "as of") if overlap.get("as_of_b") else ""),
    ]
    if overlap.get("depth_caveat"):
        lines += ["", f"⚠  {overlap['depth_caveat']}"]
    for warning in overlap.get("warnings") or []:
        lines.append(f"⚠  {warning}")
    shared = overlap["shared"]
    if shared:
        lines += ["", f"{'Symbol':<8}  {'w(' + a + ')':>9}  {'w(' + b + ')':>9}  {'overlap':>9}"]
        lines.append(f"{'-'*8}  {'-'*9}  {'-'*9}  {'-'*9}")
        for symbol, wa, wb, contribution in shared[:max_rows]:
            lines.append(
                f"{symbol:<8}  {_fmt_pct(wa):>9}  {_fmt_pct(wb):>9}  "
                f"{_fmt_pct(contribution):>9}"
            )
        if len(shared) > max_rows:
            rest = sum(c for *_x, c in shared[max_rows:])
            lines.append(
                f"… {len(shared) - max_rows} more shared names contributing "
                f"{_fmt_pct(rest)}"
            )
    lines += ["", f"Note: {overlap['methodology_note']}"]
    return "\n".join(lines)


def render_screen(outcome: dict[str, Any], limit: int = 40) -> str:
    """Plain-text screener output (§5.5) — same content as the tab."""
    from ..core import SIGNALS_CAVEAT

    lines = [
        f"Screened {outcome['universe_size']} unique holdings across "
        f"{', '.join(outcome['funds'])} — {outcome['matched']} match.",
        "",
        f"{'Symbol':<8} {'Funds':<14} {'AggWt':>7} {'Upside':>8} {'Pctile':>7} "
        f"{'Insider':>8} {'Inst':>6} {'Sector':<22}",
        "-" * 84,
    ]
    for row in outcome["rows"][:limit]:
        def fmt(value: float | None, spec: str = "+.2f") -> str:
            return format(value, spec) if value is not None else "n/a"

        lines.append(
            f"{row['symbol']:<8} {'+'.join(row['funds'])[:14]:<14} "
            f"{row['aggregate_weight'] * 100.0:>6.2f}% "
            f"{fmt(row.get('upside'), '+.1%'):>8} "
            f"{fmt(row.get('percentile'), '.0f'):>7} "
            f"{fmt(row.get('insider')):>8} {fmt(row.get('institutional')):>6} "
            f"{str(row.get('sector') or '—')[:22]:<22}"
        )
    if outcome["matched"] > limit:
        lines.append(f"… {outcome['matched'] - limit} more rows (raise --limit)")
    for warning in outcome.get("warnings") or []:
        lines.append(f"⚠  {warning}")
    lines += ["", f"Note: {SIGNALS_CAVEAT}"]
    return "\n".join(lines)


def render_delta_line(delta: dict[str, Any] | None) -> str:
    """Run-over-run delta line for the CLI (mirrors the GUI's wording)."""
    if not delta:
        return ""
    prev_ts = str(delta.get("prev_ts") or "")[:10] or "earlier"
    prev = delta.get("prev_blended")
    curr = delta.get("curr_blended")
    text = (
        f"vs last run ({prev_ts}): {_fmt_upside(prev)} → {_fmt_upside(curr)}"
    )
    driver = delta.get("driver")
    if driver:
        text += f" — driven mainly by {driver}"
    return text


# --- Export ----------------------------------------------------------------


def to_dict(report: FundReport) -> dict[str, Any]:
    """Full report as a JSON-serializable dict (used by ``--json``)."""
    return {
        "fund": report.fund,
        "fund_quote_type": report.fund_quote_type,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_top": report.requested_top,
        "holdings_analyzed": len(report.rows),
        "blended_upside": report.blended_upside,
        "blended_low": report.blended_low,
        "blended_high": report.blended_high,
        "top_n_weight": report.top_n_weight,
        "covered_weight": report.covered_weight,
        "coverage_of_top_n": report.coverage_of_top_n,
        "range_weight": report.range_weight,
        "low_coverage": report.low_coverage,
        "target_stats_used": report.target_stats_used,
        "warnings": report.warnings,
        "holdings_as_of": report.holdings_as_of,
        "caveats": [DISCLAIMER, STALENESS_NOTE],
        "holdings": [
            {
                "symbol": r.holding.symbol,
                "name": r.holding.name,
                "weight": r.holding.weight,
                "resolved_symbol": r.quote.resolved_symbol,
                "quote_type": r.quote.quote_type,
                "price": r.quote.price,
                "currency": r.quote.currency,
                "target": r.quote.target,
                "target_stat": r.quote.target_stat,
                "target_low": r.quote.target_low,
                "target_high": r.quote.target_high,
                "upside": r.quote.upside,
                "n_analysts": r.quote.n_analysts,
                "flags": r.quote.flags,
                "in_blend": r.in_blend,
                "error": r.quote.error,
            }
            for r in report.rows
        ],
    }


def write_json(report: FundReport, path: str | Path) -> None:
    """Write the full report dict to ``path`` as pretty-printed JSON."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(to_dict(report), fh, indent=2)
        fh.write("\n")


_CSV_FIELDS = (
    "symbol",
    "name",
    "weight",
    "resolved_symbol",
    "quote_type",
    "price",
    "currency",
    "target",
    "target_stat",
    "target_low",
    "target_high",
    "upside",
    "n_analysts",
    "flags",
    "in_blend",
    "error",
)


def write_csv(report: FundReport, path: str | Path) -> None:
    """Write one row per holding to ``path`` as CSV (flags joined with ``|``).

    Every cell is passed through the CSV-injection guard (T5) so a provider- or
    issuer-supplied name/symbol beginning with ``= + - @`` cannot execute when
    the file is opened in a spreadsheet.
    """
    from ..security import sanitize_csv_cell

    holdings = to_dict(report)["holdings"]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for entry in holdings:
            entry = dict(entry)
            entry["flags"] = "|".join(entry["flags"])
            writer.writerow({k: sanitize_csv_cell(v) for k, v in entry.items()})
