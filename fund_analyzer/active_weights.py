"""Active weights vs benchmark + active share + fee drag (pure) — §3.

Descriptive, not advisory: this shows how a fund differs from its resolved
primary benchmark ETF and what it costs, drawing every figure from data the
engine already fetches (fund holdings, the benchmark ETF's issuer holdings,
expense ratios). The panel is titled "Allocation vs benchmark" — active weights
are *shown*, never "proposed"; no rebalancing suggestion lives here (§3.5).

Everything is deterministic arithmetic over supplied weight maps and expense
ratios; the provider layer fetches the inputs and passes them in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from . import format as fmt

# Plain-language active-share thresholds (disclosed, §4A.4). Descriptive only.
ACTIVE_SHARE_IDENTICAL = 1e-4    # at/below this: the fund IS the benchmark
ACTIVE_SHARE_MODEST = 0.20    # below this: "modestly different"
ACTIVE_SHARE_SUBSTANTIAL = 0.60  # above this: "substantially different"

COVERAGE_CAVEAT = (
    "Active share computed on partial benchmark holdings (top-10 only) — it is "
    "underestimated; the true figure is higher."
)


def active_share_read(active_share: float | None) -> str:
    """Plain-language reading of active share (thresholds disclosed).

    The 0% boundary matters (§D5): active share of 0 means the fund holds
    *exactly* the benchmark, so it reads "identical", never "modestly different".
    """
    if active_share is None:
        return "n/a"
    if active_share <= ACTIVE_SHARE_IDENTICAL:
        return "identical to the benchmark"
    if active_share < ACTIVE_SHARE_MODEST:
        return "modestly different from the benchmark"
    if active_share > ACTIVE_SHARE_SUBSTANTIAL:
        return "substantially different from the benchmark"
    return "moderately different from the benchmark"


@dataclass
class ActiveWeight:
    symbol: str
    name: str | None
    sector: str | None
    w_fund: float
    w_benchmark: float

    @property
    def active_weight(self) -> float:
        return self.w_fund - self.w_benchmark

    def to_dict(self) -> dict[str, Any]:
        return {"symbol": self.symbol, "name": self.name,
                "sector": fmt.display_sector(self.sector),
                "w_fund": self.w_fund, "w_benchmark": self.w_benchmark,
                "active_weight": self.active_weight}


@dataclass
class SectorActive:
    sector: str
    w_fund: float
    w_benchmark: float

    @property
    def active_weight(self) -> float:
        return self.w_fund - self.w_benchmark

    def to_dict(self) -> dict[str, Any]:
        return {"sector": fmt.display_sector(self.sector), "w_fund": self.w_fund,
                "w_benchmark": self.w_benchmark, "active_weight": self.active_weight}


@dataclass
class FeeDrag:
    """Deterministic illustration of the cost of the fee *difference* (§3.3).

    Isolates the fee difference: assumes both funds earn the same gross return
    (shown here before any market return), so only the expense-ratio gap
    compounds. An illustration, never a prediction.
    """

    fund_expense: float
    benchmark_expense: float
    fee_difference: float
    years: int
    principal: float
    ending_fund: float
    ending_benchmark: float
    cumulative_cost: float   # extra cost of the higher fee over the window

    def to_dict(self) -> dict[str, Any]:
        return {
            "fund_expense": self.fund_expense, "benchmark_expense": self.benchmark_expense,
            "fee_difference": self.fee_difference, "years": self.years, "principal": self.principal,
            "ending_fund": self.ending_fund, "ending_benchmark": self.ending_benchmark,
            "cumulative_cost": self.cumulative_cost,
            "illustration_note": (
                f"Illustration only: on ${self.principal:,.0f} over {self.years} years, "
                "assuming both funds earn the same gross return, the expense-ratio "
                f"difference alone compounds to about ${self.cumulative_cost:,.0f}. "
                "Not a prediction of returns."
            ),
        }


@dataclass
class ActiveAnalysis:
    """Full allocation-vs-benchmark result (§3)."""

    fund: str
    benchmark_symbol: str
    benchmark_name: str | None
    active_weights: list[ActiveWeight]
    sector_active: list[SectorActive]
    active_share: float | None
    benchmark_coverage: float
    fund_coverage: float
    partial_coverage: bool
    suppressed: bool
    fund_as_of: str | None
    benchmark_as_of: str | None
    fund_expense: float | None
    benchmark_expense: float | None
    fee_drag: FeeDrag | None
    excluded: list[str] = field(default_factory=list)
    unanalyzed_tail: float | None = None
    caveats: list[str] = field(default_factory=list)
    #: Machine-readable suppression cause (collapse.REASON_*), and the one honest
    #: line the renderer shows in place of the tables/chart/costs (§1.2).
    suppression_reason: str = "ok"
    note: str = ""

    def overweights(self, n: int = 10) -> list[ActiveWeight]:
        """Positive actives, largest first — disjoint from underweights by
        construction (a zero active is in neither), so the two lists can never be
        the identical set (§D2)."""
        pos = [a for a in self.active_weights if a.active_weight > 0]
        return sorted(pos, key=lambda a: -a.active_weight)[:n]

    def underweights(self, n: int = 10) -> list[ActiveWeight]:
        """Negative actives, most-negative first — disjoint from overweights."""
        neg = [a for a in self.active_weights if a.active_weight < 0]
        return sorted(neg, key=lambda a: a.active_weight)[:n]

    @property
    def summary_line(self) -> str:
        """Purely factual juxtaposition (§3.3) — no conclusion drawn."""
        fe = "n/a" if self.fund_expense is None else f"{self.fund_expense * 100:.2f}%"
        be = "n/a" if self.benchmark_expense is None else f"{self.benchmark_expense * 100:.2f}%"
        as_ = "n/a (suppressed)" if self.suppressed or self.active_share is None else f"{self.active_share * 100:.0f}%"
        return f"expense ratio {fe} vs {be} for {self.benchmark_symbol}; active share {as_}"

    def to_dict(self, top_n: int = 10) -> dict[str, Any]:
        # When the comparison is suppressed the over/under tables, sector chart
        # and fee comparison are NOT emitted — the renderer shows `note` instead
        # of a wall of zeros (§1.2). The identity facts (fund, expense) stay.
        suppressed = self.suppressed
        return {
            "fund": self.fund, "benchmark_symbol": self.benchmark_symbol,
            "benchmark_name": self.benchmark_name,
            "active_share": self.active_share, "active_share_read": active_share_read(self.active_share),
            "suppressed": suppressed, "suppression_reason": self.suppression_reason,
            "note": self.note, "partial_coverage": self.partial_coverage,
            "benchmark_coverage": self.benchmark_coverage, "fund_coverage": self.fund_coverage,
            "overweights": [] if suppressed else [a.to_dict() for a in self.overweights(top_n)],
            "underweights": [] if suppressed else [a.to_dict() for a in self.underweights(top_n)],
            "sector_active": [] if suppressed else [s.to_dict() for s in self.sector_active],
            "fund_as_of": self.fund_as_of, "benchmark_as_of": self.benchmark_as_of,
            "fund_expense": self.fund_expense, "benchmark_expense": self.benchmark_expense,
            "fee_drag": None if suppressed else (self.fee_drag.to_dict() if self.fee_drag else None),
            "excluded": self.excluded, "unanalyzed_tail": self.unanalyzed_tail,
            "summary_line": self.summary_line, "caveats": self.caveats,
        }


# --- pure computations ------------------------------------------------------


def compute_active_share(fund_weights: Mapping[str, float],
                         benchmark_weights: Mapping[str, float]) -> float:
    """Active share = Σ|w_fund − w_bench| / 2 over the union of holdings.

    0 = identical, 1 = no overlap. Equivalent to 1 − Σ min(w_fund, w_bench)."""
    union = set(fund_weights) | set(benchmark_weights)
    total = sum(abs(fund_weights.get(s, 0.0) - benchmark_weights.get(s, 0.0)) for s in union)
    return total / 2.0


def fee_drag(fund_expense: float | None, benchmark_expense: float | None,
             *, years: int = 10, principal: float = 10_000.0) -> FeeDrag | None:
    """Cumulative cost of the fee *difference* over ``years`` (§3.3).

    Isolates the fee gap: ending value if the principal only shrinks by the
    expense ratio each year (equal gross return factored out). Deterministic,
    labeled an illustration. None if either expense ratio is missing."""
    if fund_expense is None or benchmark_expense is None:
        return None
    ending_fund = principal * (1.0 - fund_expense) ** years
    ending_bench = principal * (1.0 - benchmark_expense) ** years
    return FeeDrag(
        fund_expense=fund_expense, benchmark_expense=benchmark_expense,
        fee_difference=fund_expense - benchmark_expense, years=years, principal=principal,
        ending_fund=ending_fund, ending_benchmark=ending_bench,
        cumulative_cost=ending_bench - ending_fund,
    )


def compute_active_analysis(
    fund: str,
    benchmark_symbol: str,
    fund_rows: list[Mapping[str, Any]],
    benchmark_holdings: list[Mapping[str, Any]],
    *,
    benchmark_name: str | None = None,
    benchmark_full: bool = True,
    fund_as_of: str | None = None,
    benchmark_as_of: str | None = None,
    fund_expense: float | None = None,
    benchmark_expense: float | None = None,
    fund_sector_weights: Mapping[str, float] | None = None,
    benchmark_sector_weights: Mapping[str, float] | None = None,
    unanalyzed_tail: float | None = None,
    min_coverage: float = 0.9,
    fee_years: int = 10,
    fee_principal: float = 10_000.0,
    canonicalize=None,
    degenerate: bool = False,
    degenerate_line: str = "",
) -> ActiveAnalysis:
    """Assemble the full allocation-vs-benchmark analysis (§3).

    ``fund_rows`` are the analyzed holdings (symbol/weight/name/sector; fractions
    of the fund); ``benchmark_holdings`` the benchmark ETF's rows (symbol/weight/
    name/sector). Cash/non-equity/non-positive rows are excluded from the union
    with disclosure; partial benchmark coverage caveats or suppresses active
    share per ``min_coverage``. ``canonicalize`` maps a raw symbol to its
    normalized key (defaults to upper()).
    """
    canon = canonicalize or (lambda s: str(s or "").upper().strip())
    caveats: list[str] = []
    excluded: list[str] = []

    def weight_map(rows):
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            sym = canon(r.get("symbol"))
            w = r.get("weight")
            if not sym or w is None:
                continue
            if "non-equity" in (r.get("flags") or []) or w <= 0:
                if sym:
                    excluded.append(sym)
                continue
            entry = out.setdefault(sym, {"weight": 0.0, "name": r.get("name"), "sector": r.get("sector")})
            entry["weight"] += float(w)
            entry["name"] = entry["name"] or r.get("name")
            entry["sector"] = entry["sector"] or r.get("sector")
        return out

    fund_map = weight_map(fund_rows)
    bench_map = weight_map(benchmark_holdings)
    fund_w = {s: e["weight"] for s, e in fund_map.items()}
    bench_w = {s: e["weight"] for s, e in bench_map.items()}

    benchmark_coverage = sum(bench_w.values())
    fund_coverage = sum(fund_w.values())

    # per-holding active weights over the union
    union = sorted(set(fund_w) | set(bench_w))
    active_weights = []
    for sym in union:
        meta = fund_map.get(sym) or bench_map.get(sym) or {}
        active_weights.append(ActiveWeight(
            symbol=sym, name=meta.get("name"), sector=meta.get("sector"),
            w_fund=fund_w.get(sym, 0.0), w_benchmark=bench_w.get(sym, 0.0)))

    # sector-level active weights (prefer supplied sector maps; else aggregate)
    sector_active = _sector_active(active_weights, fund_sector_weights, benchmark_sector_weights)

    # active share + coverage handling (§3.4)
    share = compute_active_share(fund_w, bench_w)
    partial = (not benchmark_full) or benchmark_coverage < min_coverage

    # -- the section-viability gate (§1.2), shared with the stock report ------
    from .report import collapse
    viability = collapse.comparison_viability(
        degenerate=degenerate, degenerate_line=degenerate_line,
        active_weights=active_weights, benchmark_coverage=benchmark_coverage,
        min_coverage=min_coverage, benchmark_full=benchmark_full,
        fund=fund.upper(), benchmark=benchmark_symbol.upper())
    suppressed = not viability.render
    note = viability.line
    reason = viability.reason

    if suppressed:
        # No number survives a suppressed comparison — an active share resting on
        # a degenerate/partial reference would be exactly the misleading zero this
        # gate exists to prevent. The caveats that only make sense beside a shown
        # figure are dropped too; `note` carries the single honest line.
        share = None
    else:
        if partial:
            caveats.append(COVERAGE_CAVEAT)
        if fund_coverage < 0.999:
            caveats.append(
                f"The fund's unanalyzed tail ({(1 - fund_coverage) * 100:.0f}% of weight) is counted "
                "as not comparable, not zero — active share reflects the analyzed portion.")
        if excluded:
            caveats.append(f"Excluded from the union (cash/non-equity/non-positive): "
                           f"{', '.join(sorted(set(excluded))[:8])}.")
        if fund_as_of and benchmark_as_of and fund_as_of != benchmark_as_of:
            caveats.append(f"Holdings as-of differ: fund {fund_as_of} vs benchmark {benchmark_as_of}.")
        if fund_expense is None:
            caveats.append("Fund expense ratio not disclosed by source.")
        if benchmark_expense is None:
            caveats.append(f"{benchmark_symbol} expense ratio not disclosed by source.")

    drag = None if suppressed else fee_drag(
        fund_expense, benchmark_expense, years=fee_years, principal=fee_principal)

    return ActiveAnalysis(
        fund=fund.upper(), benchmark_symbol=benchmark_symbol.upper(), benchmark_name=benchmark_name,
        active_weights=active_weights, sector_active=sector_active, active_share=share,
        benchmark_coverage=benchmark_coverage, fund_coverage=fund_coverage,
        partial_coverage=partial, suppressed=suppressed,
        suppression_reason=reason, note=note,
        fund_as_of=fund_as_of, benchmark_as_of=benchmark_as_of,
        fund_expense=fund_expense, benchmark_expense=benchmark_expense, fee_drag=drag,
        excluded=sorted(set(excluded)), unanalyzed_tail=(1 - fund_coverage) if fund_coverage < 0.999 else None,
        caveats=caveats,
    )


def _sector_active(active_weights, fund_sector_weights, benchmark_sector_weights) -> list[SectorActive]:
    """Sector-level over/underweights (§3.1). Uses supplied sector maps when
    present (fund/benchmark meta), else aggregates the holding-level weights."""
    # Group on the CANONICAL display name so provider casing variants
    # (``consumer_cyclical`` vs ``Consumer Cyclical``) merge into one row.
    if fund_sector_weights or benchmark_sector_weights:
        fund_by: dict[str, float] = {}
        bench_by: dict[str, float] = {}
        for raw, w in (fund_sector_weights or {}).items():
            fund_by[fmt.display_sector(raw)] = fund_by.get(fmt.display_sector(raw), 0.0) + float(w)
        for raw, w in (benchmark_sector_weights or {}).items():
            bench_by[fmt.display_sector(raw)] = bench_by.get(fmt.display_sector(raw), 0.0) + float(w)
    else:
        fund_by, bench_by = {}, {}
        for a in active_weights:
            sec = fmt.display_sector(a.sector)
            fund_by[sec] = fund_by.get(sec, 0.0) + a.w_fund
            bench_by[sec] = bench_by.get(sec, 0.0) + a.w_benchmark
    sectors = set(fund_by) | set(bench_by)
    rows = [SectorActive(sector=s, w_fund=fund_by.get(s, 0.0), w_benchmark=bench_by.get(s, 0.0))
            for s in sectors]
    return sorted(rows, key=lambda s: -abs(s.active_weight))
