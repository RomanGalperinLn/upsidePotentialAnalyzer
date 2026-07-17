"""Upside math, per-row status, sanity gates, aggregation (§2, §9.2-9.3, §11).

Pure functions, no I/O — trivially unit-testable. The weighted figure is
renormalized over covered weight ONLY, which is why the report layer is required
to show coverage in the same block (§1.3).
"""
from __future__ import annotations

from datetime import datetime, timezone

from spyglass import config
from spyglass.models import FundReport, Holding, HoldingRow, PriceTarget, Quote


def build_row(holding: Holding, quote: Quote | None, target: PriceTarget | None,
              min_analysts: int = 1) -> HoldingRow:
    """Determine one holding's status, flags, and upside. Order of precedence:
    non-equity -> resolution -> fetch -> coverage -> conflict -> sanity -> ok."""
    flags: list[str] = []
    if holding.asset_class != "equity":
        return HoldingRow(holding, None, None, None, "not_equity", flags)
    if holding.symbol is None:
        return HoldingRow(holding, None, None, None, "resolution_failed", flags)
    if quote is None:
        return HoldingRow(holding, None, target, None, "fetch_error",
                          ["quote unavailable"])
    if target is None:
        return HoldingRow(holding, quote, None, None, "no_coverage", flags)
    if target.n_analysts is not None and target.n_analysts < min_analysts:
        return HoldingRow(holding, quote, target, None, "no_coverage",
                          [f"below --min-analysts {min_analysts}"])
    if target.currency is not None and target.currency != quote.currency:
        return HoldingRow(holding, quote, target, None, "data_conflict",
                          [f"target {target.currency} vs quote {quote.currency}"])

    # sanity gates (§9.2) — any hit => suspect, excluded from aggregates
    if quote.price <= 0:
        return HoldingRow(holding, quote, target, None, "suspect", ["price <= 0"])
    if target.mean <= 0:
        return HoldingRow(holding, quote, target, None, "suspect", ["target mean <= 0"])
    upside = target.mean / quote.price - 1.0
    if abs(upside) > config.SUSPECT_ABS_UPSIDE:
        return HoldingRow(holding, quote, target, upside, "suspect",
                          [f"|upside| {upside:+.0%} > {config.SUSPECT_ABS_UPSIDE:.0%}"])
    now = datetime.now(timezone.utc)
    if target.as_of > now or (now - target.as_of).days > 400:
        return HoldingRow(holding, quote, target, upside, "suspect",
                          ["target timestamp implausible"])

    if target.n_analysts is not None and target.n_analysts < config.LOW_CONFIDENCE_BELOW:
        flags.append("low_confidence")
    return HoldingRow(holding, quote, target, upside, "ok", flags)


def aggregate(fund_symbol: str, fund_name: str, fund_type: str, rows: list[HoldingRow],
              warnings: list[str], top_n: int, holdings_as_of=None) -> FundReport:
    ok = [r for r in rows if r.status == "ok"]
    total_weight = sum(r.holding.weight for r in rows)
    covered_weight = sum(r.holding.weight for r in ok)
    if ok and covered_weight > 0:
        weighted = sum(r.holding.weight * r.upside_pct for r in ok) / covered_weight
        mean = sum(r.upside_pct for r in ok) / len(ok)
    else:
        weighted = None
        mean = None
    return FundReport(
        fund_symbol=fund_symbol, fund_name=fund_name, fund_type=fund_type,
        holdings_as_of=holdings_as_of, top_n=top_n, rows=rows,
        weighted_upside_covered=weighted, mean_upside_covered=mean,
        covered_count=len(ok), total_count=len(rows),
        covered_weight=covered_weight, top10_weight=total_weight,
        warnings=list(warnings), generated_at=datetime.now(timezone.utc))


def merge_reports(reports: list[FundReport], allocs: list[float],
                  min_analysts: int = 1) -> tuple[FundReport, list[dict]]:
    """Compare mode (§15 phase 3): merge per-fund top holdings into one portfolio
    view using --alloc weights. Merged weight per holding = Σ allocₖ·weightₖ.
    Statuses are recomputed from the same quotes/targets (pure). Returns
    (merged_report, overlaps) where overlaps lists symbols held by 2+ funds."""
    import dataclasses as dc
    total = sum(allocs)
    fracs = [a / total for a in allocs]
    by_symbol: dict[str, dict] = {}
    for rep, frac in zip(reports, fracs):
        for row in rep.rows:
            key = row.holding.symbol or row.holding.raw_symbol or row.holding.name
            slot = by_symbol.setdefault(key, {"row": row, "weight": 0.0, "funds": {}})
            slot["weight"] += frac * row.holding.weight
            slot["funds"][rep.fund_symbol] = row.holding.weight
            if slot["row"].quote is None and row.quote is not None:
                slot["row"] = row                      # prefer the row that has data
    merged_rows = []
    overlaps = []
    for key, slot in by_symbol.items():
        src = slot["row"]
        holding = dc.replace(src.holding, weight=slot["weight"])
        merged_rows.append(build_row(holding, src.quote, src.target,
                                     min_analysts=min_analysts))
        if len(slot["funds"]) > 1:
            overlaps.append({"symbol": key, "name": src.holding.name,
                             "funds": slot["funds"], "combined": slot["weight"]})
    merged_rows.sort(key=lambda r: -r.holding.weight)
    overlaps.sort(key=lambda o: -o["combined"])
    label = " + ".join(f"{f:.0%} {r.fund_symbol}" for r, f in zip(reports, fracs))
    warnings = [w for rep in reports for w in rep.warnings]
    merged = aggregate("PORTFOLIO", label, "COMPARE", merged_rows, warnings,
                       top_n=max(r.top_n for r in reports))
    # portfolio-level top-N weight = alloc-weighted sum of each fund's top-N weight
    merged.top10_weight = sum(f * r.top10_weight for r, f in zip(reports, fracs))
    return merged, overlaps


def coverage_warnings(report: FundReport) -> list[str]:
    """Derive plain-language coverage warnings the summary must lead with (§17)."""
    out: list[str] = []
    if report.total_count == 0:
        out.append("no holdings available — nothing to analyze")
        return out
    uncovered = [r for r in report.rows
                 if r.status in ("no_coverage", "resolution_failed", "fetch_error")]
    if report.covered_count == 0:
        out.append("NO holdings had usable analyst coverage — aggregates are meaningless")
    elif uncovered:
        names = ", ".join((r.holding.raw_symbol or r.holding.name or "?") for r in uncovered[:4])
        more = f" (+{len(uncovered)-4} more)" if len(uncovered) > 4 else ""
        out.append(f"{len(uncovered)} holding(s) uncovered: {names}{more}")
    sus = [r for r in report.rows if r.status in ("suspect", "data_conflict")]
    if sus:
        out.append(f"{len(sus)} holding(s) excluded as suspect/conflicting — shown with ⚠")
    non_eq = [r for r in report.rows if r.status == "not_equity"]
    if non_eq:
        out.append(f"{len(non_eq)} non-equity line(s) (cash/bond/derivative) not analyzed")
    return out
