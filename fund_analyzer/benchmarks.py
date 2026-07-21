"""Benchmark auto-selection (pure) — size × style aware.

Every relative number in the report — alpha, beta, R², tracking error, active
return, up/down capture, the index-sensitivity table, the sector-allocation
comparison — is measured *against the benchmark*, so a wrong benchmark
corrupts the whole comparative core. The earlier version made a broad-market
index (S&P 500) the PRIMARY benchmark for every US-equity fund, which meant
mid- and small-cap funds were measured against large-cap — the bug this
module fixes.

Selection now treats **size (cap tier)** and **style (value/blend/growth)** as
two independent axes, resolves each explicitly, and picks the primary
benchmark from their intersection in a config-overridable matrix. A broad-
market secondary is added for context but clearly labeled as such — it never
drives the headline relative metrics. The chosen tier, style, detection
method (stated category vs holdings-weighted median cap), and any
discrepancy/compromise are all disclosed in the report (§4).

Precedence: explicit config override > non-equity/international/sector paths
(unchanged from v4) > size × style for US diversified equity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

# --- Cap-tier thresholds (USD) -----------------------------------------------
#
# Documented, current-ish (2026) textbook bands, config-overridable via
# ``cap_tier_bounds``. A cap is classified into the first tier whose UPPER
# bound it is below; anything at or above the "mid" bound is large:
#   micro < 300M ≤ small < 2B ≤ mid < 10B ≤ large
DEFAULT_CAP_TIER_BOUNDS: dict[str, float] = {
    "micro": 300e6,   # upper bound of micro
    "small": 2e9,     # upper bound of small
    "mid": 10e9,      # upper bound of mid; ≥ this is large
}

#: Size × style benchmark matrix (config-overridable via ``benchmark_matrix``).
#: iShares S&P/Russell style ETFs — liquid and consistent. Verified against
#: their listing families at build time (2026-07-21).
DEFAULT_BENCHMARK_MATRIX: dict[str, dict[str, str]] = {
    "large": {"value": "IVE", "blend": "IVV", "growth": "IVW"},   # S&P 500 style
    "mid":   {"value": "IJJ", "blend": "IJH", "growth": "IJK"},   # S&P MidCap 400
    "small": {"value": "IJS", "blend": "IJR", "growth": "IJT"},   # S&P SmallCap 600
    "micro": {"value": "IWC", "blend": "IWC", "growth": "IWC"},   # Micro-Cap
    "total_market": {"value": "VTI", "blend": "VTI", "growth": "VTI"},
    "multi": {"value": "VTI", "blend": "VTI", "growth": "VTI"},
}

#: Broad-market context benchmark (secondary, labeled "market context").
BROAD_CONTEXT = "VTI"          # total US market
#: Used when the fund itself IS the total market.
BROAD_CONTEXT_ALT = "IVV"

#: Funds that track the same index collapse to beta 1 / R² 1 — never a
#: like-for-like benchmark against each other.
SAME_INDEX_GROUPS: list[frozenset[str]] = [
    frozenset({"SPY", "IVV", "VOO", "SPLG"}),        # S&P 500
    frozenset({"VTI", "ITOT", "SCHB"}),               # total market
    frozenset({"IWM", "VTWO"}),                        # Russell 2000
    frozenset({"IJR", "SLY"}),                         # S&P SmallCap 600
    frozenset({"IJH", "MDY"}),                         # S&P MidCap 400
    frozenset({"QQQ", "QQQM"}),                        # Nasdaq-100
]

#: Yahoo sector-key → sector SPDR, for sector funds (v4 path, unchanged).
SECTOR_ETFS: dict[str, str] = {
    "technology": "XLK", "financial_services": "XLF", "healthcare": "XLV",
    "energy": "XLE", "industrials": "XLI", "consumer_cyclical": "XLY",
    "consumer_defensive": "XLP", "utilities": "XLU", "basic_materials": "XLB",
    "real_estate": "XLRE", "realestate": "XLRE", "communication_services": "XLC",
}

#: Non-diversified-US-equity mandates → their own benchmark, keyword → (symbol,
#: rationale). The US size×style matrix does not apply to these (v4 behavior).
NON_EQUITY_RULES: list[tuple[str, str, str]] = [
    ("muni", "MUB", "municipal bond benchmark"),
    ("bond", "AGG", "US aggregate bond benchmark"),
    ("fixed income", "AGG", "US aggregate bond benchmark"),
    ("treasury", "GOVT", "US Treasury benchmark"),
    ("emerging", "EEM", "emerging-markets benchmark (MSCI EM)"),
    ("foreign", "EFA", "developed international benchmark (MSCI EAFE)"),
    ("international", "EFA", "developed international benchmark (MSCI EAFE)"),
    ("world", "ACWI", "global equity benchmark (MSCI ACWI)"),
    ("global", "ACWI", "global equity benchmark (MSCI ACWI)"),
]


#: Ordering of pure cap tiers, small→large, for the bias-aware override rule.
_TIER_RANK: dict[str, int] = {"micro": 0, "small": 1, "mid": 2, "large": 3}


@dataclass
class Benchmark:
    """One selected benchmark and why it was chosen."""

    symbol: str
    rationale: str
    role: str  # "override" | "primary" | "secondary" | "sector" | "asset-class"


@dataclass
class Detection:
    """Resolved size/style and how it was determined (for §4 disclosure)."""

    tier: str  # large | mid | small | micro | total_market | multi
    style: str  # value | blend | growth
    method: str  # human description of the tier decision
    category: str | None = None
    category_tier: str | None = None
    holdings_tier: str | None = None
    median_cap: float | None = None
    style_resolved: bool = True
    discrepancy: str | None = None  # category vs holdings disagreement
    compromise: str | None = None   # SMID/multi or undetermined caveat
    bucket_weights: dict[str, float] = field(default_factory=dict)


# --- Category-string parsing (§2.1) ------------------------------------------

# Tier patterns, checked in order — SMID/total/multi before the plain tier
# words so "small/mid" and "all-cap" are not swallowed by "small"/"mid".
_TIER_PATTERNS: list[tuple[str, str]] = [
    (r"\bsmid\b|small\s*/?\s*mid|small\s*&\s*mid|small-?mid", "multi"),
    (r"\ball[\s-]?cap\b|multi[\s-]?cap|multicap", "multi"),
    (r"total\s*(stock|market|us)|\bwilshire\b|entire market", "total_market"),
    (r"micro[\s-]?cap|microcap", "micro"),
    (r"small[\s-]?cap|smallcap|\bsmall\b|russell\s*2000|s&p\s*600", "small"),
    (r"mid[\s-]?cap|midcap|\bmid\b|russell\s*mid|s&p\s*400", "mid"),
    (r"mega[\s-]?cap|megacap|large[\s-]?cap|largecap|\blarge\b|s&p\s*500|russell\s*1000", "large"),
]

_STYLE_PATTERNS: list[tuple[str, str]] = [
    (r"\bvalue\b", "value"),
    (r"\bgrowth\b", "growth"),
    (r"\bblend\b|\bcore\b", "blend"),
]


def parse_category(category: str | None) -> tuple[str | None, str | None]:
    """Parse a fund category string into ``(tier, style)`` — either may be None.

    Case-insensitive; handles "SMID", "small/mid", "Small-Cap Value",
    "Mid-Cap Growth", and hyphen/space variants.
    """
    if not category:
        return None, None
    text = category.lower()
    tier = next((t for pattern, t in _TIER_PATTERNS if re.search(pattern, text)), None)
    style = next((s for pattern, s in _STYLE_PATTERNS if re.search(pattern, text)), None)
    return tier, style


# --- Holdings-weighted median cap (§2.2) -------------------------------------


def weighted_median(pairs: Sequence[tuple[float, float]]) -> float | None:
    """Weighted median of ``(weight, value)`` pairs.

    The median (not the mean) is used deliberately: a fund's average cap is
    dragged upward by a handful of megacap positions, so a small-cap fund
    with a few large names would look mid or large on a mean. The weighted
    median reflects where the bulk of the portfolio's weight actually sits.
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


def holdings_tier(
    holdings: Sequence[Mapping[str, Any]] | None,
    bounds: Mapping[str, float],
    single_tier_threshold: float = 0.60,
    straddle_min: float = 0.25,
) -> tuple[str | None, float | None, dict[str, float]]:
    """Cap tier from holdings: weighted-median classification + straddle check.

    Returns ``(tier, median_cap, bucket_weights)``. ``tier`` is the median
    tier normally, or ``"multi"`` when no single tier holds
    ``single_tier_threshold`` of the (positive) weight and at least two tiers
    each hold ``straddle_min`` — i.e. the fund genuinely spans caps (SMID /
    multi-cap, §2.4). None when no usable market-cap data exists.
    """
    if not holdings:
        return None, None, {}
    pairs: list[tuple[float, float]] = []
    buckets: dict[str, float] = {}
    for row in holdings:
        cap = row.get("market_cap")
        weight = row.get("weight") or 0.0
        if "non-equity" in (row.get("flags") or []):
            continue
        if not isinstance(cap, (int, float)) or cap <= 0 or weight <= 0:
            continue
        pairs.append((float(weight), float(cap)))
        tier = classify_cap(float(cap), bounds)
        if tier:
            buckets[tier] = buckets.get(tier, 0.0) + float(weight)
    if not pairs:
        return None, None, {}
    median = weighted_median(pairs)
    total = sum(buckets.values())
    normalized = {k: v / total for k, v in buckets.items()} if total > 0 else {}
    point = classify_cap(median, bounds)
    dominant_share = max(normalized.values()) if normalized else 0.0
    spanning = sum(1 for share in normalized.values() if share >= straddle_min)
    if dominant_share < single_tier_threshold and spanning >= 2:
        return "multi", median, normalized
    return point, median, normalized


# --- Tier + style resolution (§2) --------------------------------------------


def detect_tier_style(
    meta: Mapping[str, Any] | None,
    holdings: Sequence[Mapping[str, Any]] | None,
    bounds: Mapping[str, float],
) -> Detection:
    """Resolve size tier and style via the §2 priority ladder, disclosed.

    Stated category is the first signal; the holdings-weighted median cap is
    the authoritative cross-check. On disagreement the holdings-derived tier
    wins and the discrepancy is recorded. With neither available the tier is
    ``total_market`` (never large-cap) with a flag.
    """
    meta = dict(meta or {})
    category = meta.get("category")
    category_tier, category_style = parse_category(category)
    h_tier, median_cap, buckets = holdings_tier(holdings, bounds)

    style = category_style or "blend"
    style_resolved = category_style is not None

    discrepancy = None
    compromise = None

    if category_tier and h_tier:
        if category_tier == h_tier:
            tier = category_tier
            method = f"stated category '{category}' and holdings-weighted median cap agree"
        elif h_tier == "multi":
            tier = "multi"
            method = "holdings-weighted median cap spans multiple tiers"
            compromise = (
                f"category says {category_tier}-cap, but the portfolio's weight is "
                "spread across cap tiers, so a broad benchmark plus the dominant "
                "tier is used"
            )
        elif category_tier == "multi":
            tier = h_tier  # a multi label but holdings concentrate → trust holdings
            method = f"holdings-weighted median cap concentrates in {h_tier}-cap"
        elif _TIER_RANK[h_tier] < _TIER_RANK[category_tier]:
            # Holdings indicate a SMALLER tier than stated. Because the
            # analyzed rows are the fund's top-WEIGHTED holdings — which for a
            # cap-weighted fund are its largest-cap names — the sampling bias
            # only ever pushes the median UP. A smaller-than-stated reading is
            # therefore credible (it survives the bias), so holdings win and
            # the discrepancy is disclosed (§2.2). This catches a fund labeled
            # large/mid that actually holds smaller companies.
            tier = h_tier
            discrepancy = (
                f"category says {category_tier}-cap; holdings-weighted median cap "
                f"of {_fmt_cap(median_cap)} indicates {h_tier}-cap — using "
                f"{h_tier}-cap benchmarks"
            )
            method = f"holdings-weighted median cap ({_fmt_cap(median_cap)}) overrides stated category"
        else:
            # Holdings indicate a LARGER tier than stated. This is the expected
            # direction of the top-weighted-sample bias (e.g. a small-cap fund
            # whose ten largest positions have grown into mid/large names), so
            # it is NOT treated as a real reclassification — the stated
            # category is kept and the artifact is disclosed. (Without this,
            # a genuine small-cap ETF like VB would be mis-benchmarked to
            # large-cap on its top-holdings median.)
            tier = category_tier
            method = f"stated category '{category}'"
            compromise = (
                f"the analyzed (top-weighted) holdings have a median cap of "
                f"{_fmt_cap(median_cap)}, which skews larger than the stated "
                f"{category_tier}-cap category — an expected artifact of sampling "
                "a fund's largest positions, so the stated category is retained"
            )
    elif h_tier:
        tier = h_tier
        method = f"holdings-weighted median cap ({_fmt_cap(median_cap)})"
        if h_tier == "multi":
            compromise = "the portfolio's weight spans cap tiers (SMID / multi-cap)"
    elif category_tier:
        tier = category_tier
        method = f"stated category '{category}'"
        if category_tier == "multi":
            compromise = "category indicates a multi-cap / SMID mandate"
    else:
        tier = "total_market"
        method = "undetermined (no category and no holdings cap data) — using total market"
        compromise = "size tier could not be determined; a total-market benchmark is used"

    return Detection(
        tier=tier, style=style, method=method, category=category,
        category_tier=category_tier, holdings_tier=h_tier, median_cap=median_cap,
        style_resolved=style_resolved, discrepancy=discrepancy, compromise=compromise,
        bucket_weights=buckets,
    )


# --- Selection ----------------------------------------------------------------


def dominant_sector(sector_weights: Mapping[str, float] | None) -> tuple[str, float] | None:
    """Heaviest sector and its weight, or None."""
    if not sector_weights:
        return None
    usable = {k: v for k, v in sector_weights.items() if isinstance(v, (int, float))}
    if not usable:
        return None
    key = max(usable, key=lambda k: usable[k])
    return key, float(usable[key])


def _same_index(a: str, b: str) -> bool:
    a, b = a.upper(), b.upper()
    if a == b:
        return True
    return any({a, b} <= group for group in SAME_INDEX_GROUPS)


def _matrix_pick(
    tier: str, style: str, matrix: Mapping[str, Mapping[str, str]]
) -> tuple[str | None, bool]:
    """Look up ``matrix[tier][style]``, falling back to the tier's blend.

    Returns ``(symbol, style_used)`` where ``style_used`` is False when the
    blend fallback was taken (style unresolved for this tier)."""
    row = matrix.get(tier) or DEFAULT_BENCHMARK_MATRIX.get(tier) or {}
    symbol = row.get(style)
    if symbol:
        return symbol.upper(), True
    blend = row.get("blend") or (DEFAULT_BENCHMARK_MATRIX.get(tier) or {}).get("blend")
    return (blend.upper() if blend else None), False


def select_with_detection(
    fund: str,
    meta: Mapping[str, Any] | None = None,
    holdings: Sequence[Mapping[str, Any]] | None = None,
    override: Sequence[str] | None = None,
    cap_tier_bounds: Mapping[str, float] | None = None,
    benchmark_matrix: Mapping[str, Mapping[str, str]] | None = None,
    max_benchmarks: int = 3,
    sector_concentration_threshold: float = 0.55,
) -> tuple[list[Benchmark], Detection | None]:
    """Choose benchmarks and return ``(benchmarks, detection)`` (detection is
    None for override / non-equity / sector paths)."""
    fund = fund.upper()
    bounds = {**DEFAULT_CAP_TIER_BOUNDS, **(cap_tier_bounds or {})}
    matrix = benchmark_matrix or DEFAULT_BENCHMARK_MATRIX

    # 1. Explicit override always wins (§ highest priority).
    if override:
        picks = [
            Benchmark(s.upper(), "specified in configuration", "override")
            for s in override if s
        ]
        return picks[:max_benchmarks], None

    meta = dict(meta or {})
    category = str(meta.get("category") or "").lower()

    # 2. Non-diversified-US-equity mandates keep their v4 benchmark and skip
    #    the size×style matrix entirely.
    for keyword, symbol, rationale in NON_EQUITY_RULES:
        if keyword in category:
            picks = []
            if symbol != fund:
                picks.append(Benchmark(symbol, f"{rationale} (fund category: {meta.get('category')})", "asset-class"))
            return picks or [Benchmark(BROAD_CONTEXT, "total US market (fallback)", "secondary")], None

    # 3. Sector funds: a concentrated single-sector portfolio is better
    #    compared to its sector index than to any size benchmark (v4 path).
    dominant = dominant_sector(meta.get("sector_weights"))
    category_tier, _ = parse_category(meta.get("category"))
    if (
        dominant
        and dominant[1] >= sector_concentration_threshold
        and category_tier is None  # a "Large Growth" fund is not a sector fund
        and SECTOR_ETFS.get(dominant[0])
    ):
        sector_symbol = SECTOR_ETFS[dominant[0]]
        picks = []
        if sector_symbol != fund:
            picks.append(Benchmark(
                sector_symbol,
                f"{dominant[1]:.0%} of the portfolio sits in "
                f"{dominant[0].replace('_', ' ')}, so its sector index is the "
                "closest comparison",
                "primary",
            ))
        broad = _broad_context(fund)
        if broad and all(p.symbol != broad for p in picks):
            picks.append(Benchmark(broad, "total US market, for broad-market context", "secondary"))
        return picks[:max_benchmarks], None

    # 4. US diversified equity → size × style.
    detection = detect_tier_style(meta, holdings, bounds)
    primary_symbol, style_used = _matrix_pick(detection.tier, detection.style, matrix)
    if not style_used:
        detection.style_resolved = False

    picks: list[Benchmark] = []
    if primary_symbol and _same_index(primary_symbol, fund):
        # The tier/style benchmark IS the fund's own index — substitute the
        # total market so we don't present beta 1 / R² 1 as insight.
        substitute = BROAD_CONTEXT if not _same_index(BROAD_CONTEXT, fund) else BROAD_CONTEXT_ALT
        picks.append(Benchmark(
            substitute,
            f"{fund} tracks the {detection.tier}-cap {detection.style} index itself, "
            "so the total market is used as the primary comparison instead "
            "(a fund versus its own index yields beta 1.0 and R² 1.0)",
            "primary",
        ))
        detection.compromise = (detection.compromise or "") + \
            "; fund equals its tier/style index, primary substituted to total market"
    elif primary_symbol:
        style_note = detection.style if detection.style_resolved else f"{detection.style} (style undetermined; tier blend used)"
        picks.append(Benchmark(
            primary_symbol,
            f"size-and-style peer: {detection.tier}-cap {style_note} "
            f"(tier via {detection.method})",
            "primary",
        ))

    # SMID / multi: add the dominant-tier benchmark as a secondary lean.
    if detection.tier == "multi" and detection.bucket_weights:
        lean = max(detection.bucket_weights, key=lambda k: detection.bucket_weights[k])
        lean_symbol, _ = _matrix_pick(lean, detection.style, matrix)
        if lean_symbol and all(not _same_index(lean_symbol, p.symbol) for p in picks) and not _same_index(lean_symbol, fund):
            picks.append(Benchmark(
                lean_symbol,
                f"dominant tier is {lean}-cap ({detection.bucket_weights[lean]:.0%} of "
                "weight), shown as a secondary size lean",
                "secondary",
            ))

    # Broad-market secondary context (unless already the primary).
    broad = _broad_context(fund)
    if broad and all(not _same_index(broad, p.symbol) for p in picks):
        picks.append(Benchmark(broad, "total US market, for broad-market context (not the like-for-like peer)", "secondary"))

    if not picks:  # extreme degenerate case
        fallback = _broad_context(fund) or BROAD_CONTEXT_ALT
        picks.append(Benchmark(fallback, "total US market (fallback)", "primary"))
    return picks[:max_benchmarks], detection


def select_benchmarks(
    fund: str,
    meta: Mapping[str, Any] | None = None,
    holdings: Sequence[Mapping[str, Any]] | None = None,
    override: Sequence[str] | None = None,
    cap_tier_bounds: Mapping[str, float] | None = None,
    benchmark_matrix: Mapping[str, Mapping[str, str]] | None = None,
    max_benchmarks: int = 3,
    sector_concentration_threshold: float = 0.55,
) -> list[Benchmark]:
    """Back-compatible wrapper returning just the benchmark list."""
    picks, _ = select_with_detection(
        fund, meta, holdings, override, cap_tier_bounds, benchmark_matrix,
        max_benchmarks, sector_concentration_threshold,
    )
    return picks


def _broad_context(fund: str) -> str | None:
    """The total-market context symbol, avoiding the fund's own index."""
    if _same_index(BROAD_CONTEXT, fund):
        return None if _same_index(BROAD_CONTEXT_ALT, fund) else BROAD_CONTEXT_ALT
    return BROAD_CONTEXT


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
    "explains little of this fund's movement; a persistently low R² against "
    "the size/style-matched benchmark may itself indicate the tier or style "
    "detection is off, inviting a manual benchmark override."
)
