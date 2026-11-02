"""Portfolio turnover & weight-drift analytics — pure decomposition (§1).

The one rule that makes this feature meaningful: **a weight change is not a
trade**. If a holding's price doubles its weight rises with zero manager action.
So between two snapshots we split every weight change into

  * **passive drift** — the weight a holding *would* have had if the manager did
    nothing: grow each prior weight by that holding's own total return over the
    interval, then renormalize across the prior set (the no-trade counterfactual).
  * **active change** — actual weight minus that no-trade weight: the manager's
    footprint. Entries and exits are pure active change by construction.

**Active turnover ≈ ½·Σ|active changeᵢ|** over the union of holdings (halved so a
sell-one/buy-another swap counts once — the standard turnover convention).

Naming discipline: this is *turnover* (trading activity) and *weight drift*
(position-size change). It is deliberately NEVER called "holdings volatility",
which would collide with the price-volatility already in the report.

Purity: this module takes injected per-holding interval total returns and does
no fetching, so the headline "prices move, manager idle → active turnover ≈ 0"
property is a plain unit test with no network. Holdings lacking interval price
data are moved to a disclosed *unattributable* bucket, never silently counted
as active.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

log = logging.getLogger(__name__)

#: Tier labels (2 = snapshot-derived, 1 = reported ratio only, 3 = insufficient).
TIER_SNAPSHOT = "snapshot-derived"
TIER_REPORTED_ONLY = "reported-only"
TIER_INSUFFICIENT = "insufficient-history"

NOT_REPORTED = "not reported"
SUSPECT_READ = "not reported (source value failed a plausibility check)"

#: Turnover is stored internally as a FRACTION (0.4897 = 48.97%), matching the
#: weight convention. Guard thresholds are fractions too:
#:   * hard: a value above this is impossible — real fund turnover essentially
#:     never exceeds a few hundred percent; even hyperactive strategies top out
#:     ~300–500%. 1000% (10.0) is already far beyond any real fund.
#:   * soft: high but not impossible (500–1000%) — shown, with a logged note.
#: NB: this is DELIBERATELY NOT the weights' ">1.5 → percent" heuristic — turnover
#: fractions legitimately exceed 1.5 (PTTRX ≈ 4.97 = 497%, PIMIX ≈ 6.74 = 674%),
#: so reusing that heuristic here would corrupt real high-turnover funds. See the
#: units diagnosis in the commit that added this.
TURNOVER_IMPLAUSIBLE_MAX = 10.0    # 1000% (config: turnover_implausible_max)
TURNOVER_SOFT_MAX = 5.0            # 500%


@dataclass
class ReportedTurnover:
    """Interpreted reported turnover: canonical fraction + plausibility verdict."""

    ratio: float | None            # canonical fraction for display, or None (missing/suspect)
    read: str                      # plain-language read, NOT_REPORTED, or SUSPECT_READ
    suspect: bool                  # tripped the hard implausibility guard (not displayed)
    soft_flag: bool                # in the soft band (high but shown)
    raw: float | None              # raw provider value (for logging / the confidence line)
    as_of: str | None = None


def _parse_reported(raw: Any) -> float | None:
    """Coerce a raw provider value to a number in the source's own units.

    Handles: None/empty → None; a string with a trailing ``%`` → parsed and
    divided by 100 (it was a percent); a bare number → as-is (interpreted later);
    non-numeric → None.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip().replace(",", "")
        if not s:
            return None
        is_percent = s.endswith("%")
        s = s.rstrip("%").strip()
        try:
            value = float(s)
        except ValueError:
            return None
        return value / 100.0 if is_percent else value
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def interpret_reported_turnover(
    raw: Any, *,
    implausible_max: float = TURNOVER_IMPLAUSIBLE_MAX,
    soft_max: float = TURNOVER_SOFT_MAX,
    as_of: str | None = None,
) -> ReportedTurnover:
    """Normalize a raw reported turnover value and apply the plausibility guard.

    Canonical form is a fraction. yfinance returns turnover as a fraction, but the
    field is occasionally delivered already as a percent (48.97 instead of
    0.4897) — that is the units bug. A value too large to be a fraction is
    recovered by a single ÷100 (48.97 → 0.4897 = 48.97%; legit high fractions
    like 4.97 = 497% are below the bound and left alone). If it is STILL
    impossible after that one recovery, we refuse to display a number — a
    transparent tool must not state a figure it can detect is impossible (§3).
    """
    parsed = _parse_reported(raw)
    if parsed is None:
        return ReportedTurnover(None, NOT_REPORTED, False, False, None, as_of)
    if parsed <= 0:
        # Zero is the provider's missing-value default, not a real datum: a fund
        # that never trades does not exist (even index funds rebalance), so an
        # exact 0.0 (or a negative) is "not reported", and the plain-language
        # "no reported trading" sentence must NOT render (§D9). Negatives are
        # additionally impossible and logged.
        if parsed < 0:
            log.warning("reported turnover %r is negative — treating as not reported", raw)
        return ReportedTurnover(None, NOT_REPORTED, False, False, parsed, as_of)

    value = parsed
    if value > implausible_max:            # single mis-scaled-percent recovery
        value = value / 100.0
    if value > implausible_max:            # still impossible → refuse to display
        log.warning("reported turnover %r implausible (> %g as a fraction) — suppressed",
                    raw, implausible_max)
        return ReportedTurnover(None, SUSPECT_READ, True, False, parsed, as_of)

    soft = value > soft_max
    if soft:
        log.info("reported turnover %.2f (%.0f%%) is unusually high — shown with a note",
                 value, value * 100.0)
    return ReportedTurnover(value, reported_turnover_read(value), False, soft, parsed, as_of)


def reported_turnover_read(ratio: float | None) -> str:
    """Plain-language read of a *disclosed* annual turnover ratio (Tier 1).

    ``ratio`` is a fraction (0.25 = 25%). Descriptive only — states the fact,
    never a judgment. Missing → "not reported" (never 0)."""
    if ratio is None:
        return NOT_REPORTED
    pct = ratio * 100.0
    if ratio <= 0.0:
        return "0% — no reported trading over the fiscal year"
    if 0.9 <= ratio <= 1.1:
        portion = "the entire portfolio once per year"
    elif ratio < 0.9:
        portion = f"about {pct:.0f}% of the portfolio per year"
    else:
        portion = f"the portfolio about {ratio:.1f} times per year"
    return f"{pct:.0f}% — approximately the equivalent of replacing {portion}"


def reported_asof_note(as_of: str | None) -> str:
    """Fiscal-period phrasing for the reported ratio (§4). The figure is annual
    and fiscal-year-based, so it is dated even when the source omits the date —
    honestly, never fabricated."""
    if as_of:
        return f"fiscal year ending {as_of}"
    return "annual figure; fiscal period not disclosed by the source"


def insufficient_history_state(min_interval_days: int, n_snapshots: int = 0) -> str:
    """The honest Tier 3 message when there aren't two comparable snapshots."""
    have = ""
    if n_snapshots == 1:
        have = " (one run on record so far)"
    elif n_snapshots > 1:
        have = f" ({n_snapshots} runs on record, but none far enough apart / comparable)"
    return (
        "No holdings history on record yet — this section populates as you analyze "
        "this fund over time. The first comparison needs two runs at least "
        f"{min_interval_days} days apart" + have + "."
    )


@dataclass
class WeightDecomposition:
    """Per-symbol active-vs-passive split of the weight change (§1)."""

    prior: dict[str, float]              # prior weights, attributable set only
    current: dict[str, float]            # current weights (full, echoed)
    no_trade: dict[str, float]           # counterfactual no-trade weights
    active: dict[str, float]             # current − no_trade (manager footprint)
    passive_shift: dict[str, float]      # no_trade − prior (market alone)
    active_turnover: float | None        # ½·Σ|active|
    passive_drift: float | None          # ½·Σ|no_trade − prior|
    unattributable: dict[str, float]     # prior symbols w/o interval returns → prior weight
    unattributable_weight: float
    prior_total: float                   # Σ prior weights (all, incl. unattributable)
    current_total: float
    flagged_negative: list[str] = field(default_factory=list)

    def reconciles(self, tol: float = 1e-9) -> bool:
        """Per symbol, active + passive_shift == current − prior (attributable set)."""
        for s in set(self.active) | set(self.passive_shift):
            lhs = self.active.get(s, 0.0) + self.passive_shift.get(s, 0.0)
            rhs = self.current.get(s, 0.0) - self.prior.get(s, 0.0)
            if abs(lhs - rhs) > tol:
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "prior", "current", "no_trade", "active", "passive_shift",
            "active_turnover", "passive_drift", "unattributable",
            "unattributable_weight", "prior_total", "current_total", "flagged_negative")}


def decompose_weights(
    prior: Mapping[str, float],
    current: Mapping[str, float],
    interval_returns: Mapping[str, float | None],
) -> WeightDecomposition:
    """Split the weight change between two snapshots into active vs passive (§1).

    ``interval_returns[symbol]`` is the holding's total (dividend-adjusted)
    return over the interval as a fraction (0.10 = +10%). A PRIOR holding with
    no return (missing or None) is moved to the unattributable bucket — it
    cannot enter the counterfactual — never counted as active. ENTRIES
    (current-only) need no return: their no-trade weight is 0 by construction,
    so they are pure active change.
    """
    prior_all = {s: float(w) for s, w in prior.items()}
    current = {s: float(w) for s, w in current.items()}
    prior_total = sum(prior_all.values())
    current_total = sum(current.values())

    # A prior holding is attributable only if it has an interval return.
    attributable_prior = {
        s: w for s, w in prior_all.items()
        if interval_returns.get(s) is not None
    }
    unattributable = {s: w for s, w in prior_all.items() if s not in attributable_prior}
    unattributable_weight = sum(unattributable.values())

    # No-trade counterfactual: grow each attributable prior weight by its own
    # return, renormalize across the attributable prior set so the counterfactual
    # preserves that set's total weight (analyzed set treated as a sub-portfolio).
    s_attr = sum(attributable_prior.values())
    grown = {s: w * (1.0 + float(interval_returns[s])) for s, w in attributable_prior.items()}
    g_total = sum(grown.values())
    if g_total != 0.0 and s_attr != 0.0:
        no_trade = {s: g / g_total * s_attr for s, g in grown.items()}
    else:  # degenerate (empty attributable set, or growth wiped it out)
        no_trade = {s: 0.0 for s in grown}

    # Active set: attributable prior ∪ current, excluding unattributable symbols.
    symbols = (set(attributable_prior) | set(current)) - set(unattributable)
    active: dict[str, float] = {}
    passive_shift: dict[str, float] = {}
    for s in symbols:
        nt = no_trade.get(s, 0.0)                # 0 → entry
        cur = current.get(s, 0.0)                # 0 → exit
        pr = attributable_prior.get(s, 0.0)      # 0 → entry
        active[s] = cur - nt
        passive_shift[s] = nt - pr

    active_turnover = 0.5 * sum(abs(v) for v in active.values()) if symbols else None
    passive_drift = 0.5 * sum(abs(v) for v in passive_shift.values()) if attributable_prior else None

    flagged_negative = sorted(
        s for s in set(prior_all) | set(current)
        if prior_all.get(s, 0.0) < 0.0 or current.get(s, 0.0) < 0.0
    )

    return WeightDecomposition(
        prior=attributable_prior, current=current, no_trade=no_trade,
        active=active, passive_shift=passive_shift,
        active_turnover=active_turnover, passive_drift=passive_drift,
        unattributable=unattributable, unattributable_weight=unattributable_weight,
        prior_total=prior_total, current_total=current_total,
        flagged_negative=flagged_negative,
    )


def no_trade_weights(
    prior: Mapping[str, float], interval_returns: Mapping[str, float | None]
) -> dict[str, float]:
    """Just the no-trade counterfactual vector (for tests / the 'manager idle'
    fixture construction)."""
    return decompose_weights(prior, {}, interval_returns).no_trade


# --- Tier 2: per-interval metrics (§3) ---------------------------------------


@dataclass
class Snapshot:
    """One stored snapshot's turnover-relevant fields."""

    as_of: str | None                       # holdings as-of date (endpoint we use)
    holdings: dict[str, float]              # symbol → weight
    full: bool | None = None               # holdings_full (depth signal)
    count: int | None = None               # total_holdings_count
    ts_utc: str | None = None              # run timestamp (fallback endpoint only)

    def endpoint(self) -> str | None:
        return self.as_of or (self.ts_utc[:10] if self.ts_utc else None)


@dataclass
class IntervalTurnover:
    """Turnover & weight-drift metrics for one interval between two snapshots."""

    start_as_of: str | None
    end_as_of: str | None
    days: int | None
    interval_label: str
    depth_start: str
    depth_end: str
    depth_note: str
    skipped: bool = False
    skip_reason: str | None = None
    # headline
    active_turnover: float | None = None            # per-interval (raw)
    active_turnover_annualized: float | None = None
    passive_drift: float | None = None
    annualized: bool = False
    # entries / exits
    entries: list[dict[str, Any]] = field(default_factory=list)
    exits: list[dict[str, Any]] = field(default_factory=list)
    entry_weight: float = 0.0
    exit_weight: float = 0.0
    # top moves (manager's largest active changes)
    top_increases: list[dict[str, Any]] = field(default_factory=list)
    top_decreases: list[dict[str, Any]] = field(default_factory=list)
    # deltas
    holdings_count_start: int | None = None
    holdings_count_end: int | None = None
    holdings_count_change: int | None = None
    hhi_start: float | None = None
    hhi_end: float | None = None
    hhi_change: float | None = None
    effn_start: float | None = None
    effn_end: float | None = None
    effn_change: float | None = None
    stability: float | None = None                  # share of prior weight still held
    unattributable_weight: float = 0.0
    flagged_negative: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "start_as_of", "end_as_of", "days", "interval_label", "depth_start",
            "depth_end", "depth_note", "skipped", "skip_reason",
            "active_turnover", "active_turnover_annualized", "passive_drift", "annualized",
            "entries", "exits", "entry_weight", "exit_weight",
            "top_increases", "top_decreases",
            "holdings_count_start", "holdings_count_end", "holdings_count_change",
            "hhi_start", "hhi_end", "hhi_change", "effn_start", "effn_end", "effn_change",
            "stability", "unattributable_weight", "flagged_negative")}


def _parse_day(value: str | None) -> _dt.date | None:
    if not value:
        return None
    try:
        return _dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _depth_label(snap: Snapshot) -> str:
    if snap.full is True:
        return "full holdings"
    if snap.full is False:
        return f"top {snap.count}" if snap.count else "top holdings"
    return "unknown depth"


def _concentration(weights: Mapping[str, float]) -> tuple[float | None, float | None]:
    from .core import concentration
    return concentration(list(weights.values()))


def compute_interval_turnover(
    start: Snapshot,
    end: Snapshot,
    interval_returns: Mapping[str, float | None],
    *,
    min_interval_days: int = 20,
    annualize: bool = True,
    top_moves: int = 10,
    require_same_depth: bool = True,
) -> IntervalTurnover:
    """Full Tier-2 metrics for one snapshot pair (§3). Pure, n/a-safe.

    Endpoints are the HOLDINGS as-of dates (not run timestamps). Sub-minimum
    intervals and mixed-depth pairs are skipped with a reason (or, when
    ``require_same_depth`` is False, mixed depth restricts to the overlapping
    set and suppresses entries/exits so a depth change alone never fabricates
    turnover). Annualization is by actual elapsed days and always labeled.
    """
    d0, d1 = start.endpoint(), end.endpoint()
    depth_start, depth_end = _depth_label(start), _depth_label(end)
    day0, day1 = _parse_day(d0), _parse_day(d1)
    days = (day1 - day0).days if (day0 and day1) else None
    label = _interval_label(d0, d1, days)

    def skip(reason: str, note: str = "") -> IntervalTurnover:
        return IntervalTurnover(
            start_as_of=d0, end_as_of=d1, days=days, interval_label=label,
            depth_start=depth_start, depth_end=depth_end, depth_note=note,
            skipped=True, skip_reason=reason,
            holdings_count_start=start.count, holdings_count_end=end.count)

    # -- guards ---------------------------------------------------------------
    if days is not None and days < min_interval_days:
        return skip(f"interval of {days} day(s) is below the {min_interval_days}-day "
                    "minimum — too short to be a meaningful comparison "
                    "(likely a stale-file republication)")

    mixed_depth = start.full is not None and end.full is not None and start.full != end.full
    depth_note = f"depth: {depth_start} → {depth_end}"
    prior_h, current_h = dict(start.holdings), dict(end.holdings)
    entries_suppressed = False
    if mixed_depth:
        if require_same_depth:
            return skip(
                f"depth mismatch ({depth_start} vs {depth_end}); comparing them would "
                "fabricate entries/exits. Set turnover_require_same_depth=false to compare "
                "the overlapping holdings instead.", depth_note)
        # restrict to the overlapping analyzed set; entries/exits can't be told
        # apart from depth artifacts, so suppress them (never phantom turnover).
        common = set(prior_h) & set(current_h)
        prior_h = {s: w for s, w in prior_h.items() if s in common}
        current_h = {s: w for s, w in current_h.items() if s in common}
        entries_suppressed = True
        depth_note += (f" — restricted to {len(common)} overlapping holdings; "
                       "entries/exits suppressed (not distinguishable from depth changes)")

    # -- decomposition --------------------------------------------------------
    decomp = decompose_weights(prior_h, current_h, interval_returns)
    result = IntervalTurnover(
        start_as_of=d0, end_as_of=d1, days=days, interval_label=label,
        depth_start=depth_start, depth_end=depth_end, depth_note=depth_note,
        active_turnover=decomp.active_turnover, passive_drift=decomp.passive_drift,
        unattributable_weight=decomp.unattributable_weight,
        flagged_negative=list(decomp.flagged_negative),
        holdings_count_start=start.count if start.count is not None else len(start.holdings),
        holdings_count_end=end.count if end.count is not None else len(end.holdings))

    # annualize (labeled), never present a raw interval figure as annual
    if annualize and decomp.active_turnover is not None and days and days > 0:
        result.active_turnover_annualized = decomp.active_turnover * 365.0 / days
        result.annualized = True

    # entries / exits (unless suppressed by the depth guard)
    if not entries_suppressed:
        entries = [{"symbol": s, "weight": current_h[s]}
                   for s in current_h if s not in prior_h]
        exits = [{"symbol": s, "weight": prior_h[s]}
                 for s in prior_h if s not in current_h]
        result.entries = sorted(entries, key=lambda e: -abs(e["weight"]))
        result.exits = sorted(exits, key=lambda e: -abs(e["weight"]))
        result.entry_weight = sum(e["weight"] for e in entries)
        result.exit_weight = sum(e["weight"] for e in exits)

    # top active moves (manager's largest footprints)
    moves = sorted(decomp.active.items(), key=lambda kv: kv[1])
    result.top_decreases = [{"symbol": s, "active": v} for s, v in moves if v < 0][:top_moves]
    result.top_increases = [{"symbol": s, "active": v} for s, v in reversed(moves) if v > 0][:top_moves]

    # concentration + count deltas (reusing v2 concentration)
    result.hhi_start, result.effn_start = _concentration(start.holdings)
    result.hhi_end, result.effn_end = _concentration(end.holdings)
    result.hhi_change = _delta(result.hhi_end, result.hhi_start)
    result.effn_change = _delta(result.effn_end, result.effn_start)
    if result.holdings_count_start is not None and result.holdings_count_end is not None:
        result.holdings_count_change = result.holdings_count_end - result.holdings_count_start

    # stability — share of prior weight in names still held
    prior_sum = sum(w for w in prior_h.values() if w > 0)
    if prior_sum > 0:
        retained = sum(w for s, w in prior_h.items() if w > 0 and s in current_h)
        result.stability = retained / prior_sum

    return result


def _delta(a: float | None, b: float | None) -> float | None:
    return (a - b) if (a is not None and b is not None) else None


def _interval_label(d0: str | None, d1: str | None, days: int | None) -> str:
    span = f" ({days} days)" if days is not None else ""
    return f"{d0 or '?'} → {d1 or '?'}{span}"


# --- 3-tier assembly + conclusion (§2, §5) -----------------------------------

METHODOLOGY = (
    "Active turnover is ½·Σ|active changeᵢ|, where active change is the actual "
    "weight minus a no-trade counterfactual — each prior weight grown by that "
    "holding's own total return over the interval, then renormalized across the "
    "prior set. It isolates the manager's trading from price movement (shown "
    "separately as passive drift). Per-interval figures are annualized by the "
    "actual elapsed days (×365/Δdays) and labeled with their interval; the "
    "halving convention makes trimming one holding to fund another count once, "
    "not twice."
)


@dataclass
class TurnoverBlock:
    """The assembled three-tier turnover section for one fund."""

    tier: str
    reported_ratio: float | None       # canonical fraction (None if missing/suspect)
    reported_read: str
    reported_as_of: str | None
    latest: IntervalTurnover | None
    intervals: list[IntervalTurnover]
    insufficient_state: str | None
    conclusion: str | None
    methodology: str
    n_snapshots: int
    dashboard_line: str
    reported_suspect: bool = False     # tripped the implausibility guard
    reported_soft: bool = False        # high but shown (soft band)
    reported_raw: float | None = None  # raw provider value (for the confidence line)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier, "reported_ratio": self.reported_ratio,
            "reported_read": self.reported_read, "reported_as_of": self.reported_as_of,
            "latest": self.latest.to_dict() if self.latest else None,
            "intervals": [it.to_dict() for it in self.intervals],
            "insufficient_state": self.insufficient_state, "conclusion": self.conclusion,
            "methodology": self.methodology, "n_snapshots": self.n_snapshots,
            "dashboard_line": self.dashboard_line,
            "reported_suspect": self.reported_suspect, "reported_soft": self.reported_soft,
            "reported_raw": self.reported_raw,
        }


def _pct(x: float | None, places: int = 0) -> str:
    return "n/a" if x is None else f"{x * 100.0:.{places}f}%"


def assemble_turnover_block(
    *,
    reported_ratio: float | None,
    reported_as_of: str | None,
    intervals: list[IntervalTurnover],
    n_snapshots: int,
    min_interval_days: int,
    implausible_max: float = TURNOVER_IMPLAUSIBLE_MAX,
) -> TurnoverBlock:
    """Decide the tier and build the section (§2, §5). Pure.

    ``reported_ratio`` is the RAW provider value; it is normalized and
    plausibility-checked here (:func:`interpret_reported_turnover`). Tier 1
    (reported ratio) is the always-present headline — but a value that fails the
    guard renders "not reported (failed a plausibility check)" with NO number and
    NO "times per year" sentence (§3.3). Tier 2 metrics render when a usable
    interval exists; otherwise the honest Tier 3 state.
    """
    usable = [it for it in intervals if not it.skipped and it.active_turnover is not None]
    reported = interpret_reported_turnover(
        reported_ratio, implausible_max=implausible_max, as_of=reported_as_of)

    conclusion = None
    insufficient_state = None
    latest = usable[-1] if usable else None

    if latest is not None:
        tier = TIER_SNAPSHOT
        conclusion = _conclusion_sentence(latest)
    else:
        tier = TIER_INSUFFICIENT
        insufficient_state = insufficient_history_state(min_interval_days, n_snapshots)

    # dashboard one-liner: reported ratio (+ its fiscal as-of when a value shows)
    reported_bit = f"Reported turnover: {reported.read}"
    if reported.ratio is not None:
        reported_bit += f" ({reported_asof_note(reported_as_of)})"
    parts = [reported_bit]
    if latest is not None:
        atv = latest.active_turnover_annualized if latest.annualized else latest.active_turnover
        parts.append(f"latest active turnover {_pct(atv)} (annualized) over {latest.interval_label}")
    dashboard_line = "; ".join(parts) + "."

    return TurnoverBlock(
        tier=tier, reported_ratio=reported.ratio, reported_read=reported.read,
        reported_as_of=reported_as_of, latest=latest, intervals=intervals,
        insufficient_state=insufficient_state, conclusion=conclusion,
        methodology=METHODOLOGY, n_snapshots=n_snapshots, dashboard_line=dashboard_line,
        reported_suspect=reported.suspect, reported_soft=reported.soft_flag,
        reported_raw=reported.raw)


def _conclusion_sentence(it: IntervalTurnover) -> str:
    """Deterministic, non-advisory templated sentence (§5)."""
    atv = it.active_turnover_annualized if it.annualized else it.active_turnover
    ann = " (annualized)" if it.annualized else ""
    k, j = len(it.entries), len(it.exits)
    return (
        f"Between {it.start_as_of} and {it.end_as_of}, approximately {_pct(atv)} of the "
        f"portfolio's weight changed beyond price movement{ann}, with {k} new "
        f"position{'s' if k != 1 else ''} and {j} exit{'s' if j != 1 else ''}."
    )
