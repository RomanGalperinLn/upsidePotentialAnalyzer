"""Benchmark primitives shared by the resolver (pure, no I/O).

The benchmark *selection* logic now lives in :mod:`fund_analyzer.benchmark` (the
four-layer, empirically-validated resolver). This module keeps only the small,
stable primitives that both the resolver and the report reuse: the cap-tier
bounds and classifier, the weighted-median cap, the same-index (degenerate
self-benchmark) groups, the ``Benchmark`` value object, cap formatting, and the
benchmark-fit caveat. Keeping them here avoids a circular import and keeps the
resolver focused on layering rather than arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

# --- Cap-tier thresholds (USD) -----------------------------------------------
#
# Documented textbook bands, config-overridable via ``cap_tier_bounds``. A cap
# is classified into the first tier whose UPPER bound it is below; anything at
# or above the "mid" bound is large:
#   micro < 1B ≤ small < 8B ≤ mid < 45B ≤ large
#
# Calibrated to CURRENT index breakpoints, not textbook bands (audit F-3: the
# old 2B/10B bounds classified real mid-cap funds — RPMGX, median cap $37.7B —
# and even small-value funds as "large"). $8B is S&P's SmallCap 600 / MidCap
# 400 eligibility boundary (2025); $45B ≈ the Russell Midcap upper bound. A
# fund's *weighted* median cap also skews toward its largest positions (and
# Yahoo supplies only top-10 holdings), so generous upper bounds are the
# honest calibration.
DEFAULT_CAP_TIER_BOUNDS: dict[str, float] = {
    "micro": 1e9,     # upper bound of micro
    "small": 8e9,     # upper bound of small
    "mid": 45e9,      # upper bound of mid; ≥ this is large
}

#: Funds that track the same index collapse to beta 1 / R² 1 — never a
#: like-for-like benchmark against each other (the degenerate self-benchmark
#: rule). Extend as needed.
SAME_INDEX_GROUPS: list[frozenset[str]] = [
    frozenset({"SPY", "IVV", "VOO", "SPLG"}),         # S&P 500
    frozenset({"VTI", "ITOT", "SCHB"}),                # US total market
    frozenset({"IWM", "VTWO"}),                        # Russell 2000
    frozenset({"IWB", "VONE"}),                        # Russell 1000
    frozenset({"IJR", "SLY"}),                         # S&P SmallCap 600
    frozenset({"IJH", "MDY"}),                         # S&P MidCap 400
    frozenset({"QQQ", "QQQM"}),                        # Nasdaq-100
    frozenset({"ACWX", "CWI"}),                        # MSCI ACWI ex US
    frozenset({"EFA", "IEFA"}),                        # MSCI EAFE
    frozenset({"VXUS", "IXUS"}),                        # total international
    frozenset({"VWO", "IEMG", "EEM"}),                 # emerging markets
]


@dataclass
class Benchmark:
    """One selected benchmark and why it was chosen (report consumes this)."""

    symbol: str
    rationale: str
    role: str  # "override" | "primary" | "stated" | "secondary" | "sector" | "asset-class"


# --- cap-tier math (used by the resolver's holdings layer) -------------------


def weighted_median(pairs: Sequence[tuple[float, float]]) -> float | None:
    """Weighted median of ``(weight, value)`` pairs.

    The median (not the mean) is used deliberately: a fund's average cap is
    dragged upward by a handful of megacap positions, so a small-cap fund with
    a few large names would look mid or large on a mean. The weighted median
    reflects where the bulk of the portfolio's weight actually sits.
    """
    usable = sorted(((v, w) for w, v in pairs if w > 0 and v > 0), key=lambda p: p[0])
    total = sum(w for _v, w in usable)
    if total <= 0:
        return None
    cumulative = 0.0
    half = total / 2.0
    for value, weight in usable:
        cumulative += weight
        if cumulative >= half:
            return value
    return usable[-1][0]


def classify_cap(cap: float | None, bounds: Mapping[str, float]) -> str | None:
    """Classify a market cap into a size tier by ``bounds``."""
    if cap is None or cap <= 0:
        return None
    if cap < bounds.get("micro", DEFAULT_CAP_TIER_BOUNDS["micro"]):
        return "micro"
    if cap < bounds.get("small", DEFAULT_CAP_TIER_BOUNDS["small"]):
        return "small"
    if cap < bounds.get("mid", DEFAULT_CAP_TIER_BOUNDS["mid"]):
        return "mid"
    return "large"


def _fmt_cap(cap: float | None) -> str:
    if cap is None:
        return "n/a"
    if cap >= 1e12:
        return f"${cap / 1e12:.1f}T"
    if cap >= 1e9:
        return f"${cap / 1e9:.1f}B"
    if cap >= 1e6:
        return f"${cap / 1e6:.0f}M"
    return f"${cap:,.0f}"


BENCHMARK_FIT_CAVEAT = (
    "Relative figures (alpha, beta, tracking error, active return) are only "
    "as meaningful as the benchmark fit. A low R² means the benchmark "
    "explains little of this fund's movement. The resolver validates its choice "
    "against the fund's own returns (see the empirical-fit table) and switches "
    "or flags when the metadata-derived benchmark fits poorly."
)
