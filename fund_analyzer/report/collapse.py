"""When a block has too little data to be worth a grid (§2.1).

The single worst failure mode of a generated report is the *n/a wall*: a table
that renders its full skeleton and fills it with dashes. It costs the reader a
page, tells them nothing, and makes a thin-coverage security look like a broken
program rather than a security the provider simply does not cover.

This module is the one place that decides. It counts how many of a block's
values are actually present and returns one of three verdicts:

``RENDER``
    Enough data — draw the block normally.
``COLLAPSE``
    Some data, but a minority. Draw **one informative line** that still carries
    the facts that exist, and drop the skeleton.
``OMIT``
    No data at all. Drop the block entirely; the caller emits a single note.

The threshold is :data:`DEFAULT_MIN_DATA_RATIO` (0.4), overridable per report
through the ``section_min_data_ratio`` config key. It is deliberately a *ratio*,
not a count: a 3-cell block with 1 value and a 23-cell block with 8 are the same
kind of thin, and a fixed count would treat them very differently.

Nothing here formats or escapes — callers own their wording, because a good
collapse line is section-specific ("Only 2 analysts cover this stock" reads
nothing like "Fundamentals unavailable for this security").
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .. import format as fmt

#: Below this fraction of present values, a block collapses to one line (§2.1).
DEFAULT_MIN_DATA_RATIO = 0.4

RENDER = "render"
COLLAPSE = "collapse"
OMIT = "omit"


@dataclass(frozen=True)
class Verdict:
    """How a block should be rendered, and the counts that decided it."""

    mode: str
    present: int
    total: int
    ratio: float
    min_ratio: float

    @property
    def render(self) -> bool:
        return self.mode == RENDER

    @property
    def collapsed(self) -> bool:
        return self.mode == COLLAPSE

    @property
    def omitted(self) -> bool:
        return self.mode == OMIT

    @property
    def counts_phrase(self) -> str:
        """``4 of 23`` — the honest denominator, always disclosed."""
        return f"{self.present} of {self.total}"

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "present": self.present, "total": self.total,
                "ratio": round(self.ratio, 4), "min_ratio": self.min_ratio}


def present_count(values: Iterable[Any]) -> int:
    """How many values are real numbers (not None/NaN/``n/a``/``—``/blank).

    Accepts raw values *or* already-formatted strings, because some blocks only
    keep the rendered cell by the time this runs.
    """
    n = 0
    for value in values:
        if isinstance(value, str):
            token = value.strip()
            if token and token not in (fmt.NA, "—", "-", "–"):
                n += 1
        elif not fmt.is_missing(value):
            n += 1
    return n


def assess(
    values: Sequence[Any], *, min_ratio: float = DEFAULT_MIN_DATA_RATIO
) -> Verdict:
    """Decide RENDER / COLLAPSE / OMIT for a block of ``values`` (§2.1).

    An empty block is OMIT, not a division by zero. ``min_ratio`` outside
    ``[0, 1]`` is clamped, so a malformed config value can never make every
    section vanish (or every n/a wall reappear).
    """
    bound = min(1.0, max(0.0, float(min_ratio)))
    total = len(values)
    if total == 0:
        return Verdict(OMIT, 0, 0, 0.0, bound)
    present = present_count(values)
    ratio = present / total
    if present == 0:
        mode = OMIT
    elif ratio < bound:
        mode = COLLAPSE
    else:
        mode = RENDER
    return Verdict(mode, present, total, ratio, bound)


def min_data_ratio(config: Any) -> float:
    """The configured threshold, falling back to the default. Never raises."""
    try:
        return float(getattr(config, "section_min_data_ratio", DEFAULT_MIN_DATA_RATIO))
    except (TypeError, ValueError):
        return DEFAULT_MIN_DATA_RATIO


# --- comparative-section viability gate (§1.2) -------------------------------
#
# A comparative section (allocation-vs-benchmark, relative costs, over/under-
# weights) is only meaningful when it has a DIFFERENT, adequately-covered
# reference to compare against. When it doesn't, rendering a wall of zeros reads
# as an analytical result and is worse than an omission. This one gate decides
# suppression for every such section, in the same module as the stock report's
# collapse so there is a single implementation across both reports.

#: A comparison this far from zero (in weight fraction) counts as real signal;
#: everything below is "all the actives are ≈ 0", i.e. degenerate by content.
ACTIVE_TOLERANCE = 1e-4

REASON_OK = "ok"
REASON_DEGENERATE = "degenerate"      # fund is its own benchmark (structural)
REASON_ALL_ZERO = "all_zero"          # actives ≈ 0 (identical holdings, any cause)
REASON_MISSING = "missing"            # no benchmark holdings / no comparison inputs
REASON_LOW_COVERAGE = "low_coverage"  # benchmark holdings too partial to trust


@dataclass(frozen=True)
class Viability:
    """Whether a comparative section should render, and the one line if not."""

    render: bool
    reason: str
    line: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"render": self.render, "reason": self.reason, "line": self.line}


def comparison_viability(
    *,
    degenerate: bool = False,
    degenerate_line: str = "",
    active_weights: Sequence[Any] | None = None,
    benchmark_coverage: float | None = None,
    min_coverage: float = 0.9,
    benchmark_full: bool = True,
    fund: str = "the fund",
    benchmark: str = "the benchmark",
    tolerance: float = ACTIVE_TOLERANCE,
) -> Viability:
    """Decide whether an allocation-vs-benchmark section is worth rendering (§1.2).

    Checked in priority order, each returning one honest line:

    1. **degenerate** — the fund IS its benchmark (resolver flag). Not applicable.
    2. **missing** — no benchmark holdings at all.
    3. **all-zero** — every active weight is within ``tolerance`` of zero, i.e.
       the fund and benchmark hold the same things in the same weights (an
       S&P-500 fund vs a *different* S&P-500 ETF lands here even if the tickers
       differ — the same degeneracy by content).
    4. **low-coverage** — the benchmark's holdings are too partial for the
       figure to mean anything (top-10 only), so it is suppressed, not footnoted.
    """
    if degenerate:
        return Viability(False, REASON_DEGENERATE, degenerate_line or (
            f"{fund} is the benchmark for its category; allocation-vs-benchmark "
            "and relative-cost comparisons are not applicable."))

    rows = list(active_weights or [])
    # "Missing" = there is no benchmark to compare against. The union still holds
    # the fund's OWN positions when the benchmark is empty, so emptiness is judged
    # by the benchmark's coverage (≈0), not by the union being empty.
    if not rows or (benchmark_coverage is not None and benchmark_coverage <= tolerance):
        return Viability(False, REASON_MISSING,
                         f"No benchmark holdings available for {benchmark}, so the "
                         "allocation-vs-benchmark comparison is omitted.")

    def _active(row: Any) -> float:
        val = getattr(row, "active_weight", None)
        if val is None and isinstance(row, Mapping):
            val = row.get("active_weight")
        return abs(float(val)) if val is not None else 0.0

    if all(_active(r) <= tolerance for r in rows):
        return Viability(False, REASON_ALL_ZERO,
                         f"{fund} holds effectively the same positions as {benchmark} "
                         "in the same weights, so there are no active over- or "
                         "underweights to show.")

    if (not benchmark_full) and benchmark_coverage is not None \
            and benchmark_coverage < min_coverage:
        return Viability(False, REASON_LOW_COVERAGE,
                         f"Only partial benchmark holdings are available for {benchmark} "
                         f"({benchmark_coverage * 100:.0f}% of weight, below the "
                         f"{min_coverage * 100:.0f}% needed); the allocation-vs-benchmark "
                         "comparison is suppressed rather than shown on partial data.")

    return Viability(True, REASON_OK)
