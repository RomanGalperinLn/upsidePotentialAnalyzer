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

from dataclasses import dataclass, field
from typing import Any, Mapping

#: Tier labels (2 = snapshot-derived, 1 = reported ratio only, 3 = insufficient).
TIER_SNAPSHOT = "snapshot-derived"
TIER_REPORTED_ONLY = "reported-only"
TIER_INSUFFICIENT = "insufficient-history"

NOT_REPORTED = "not reported"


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
