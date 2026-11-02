"""Four-layer benchmark resolver — research-backed, empirically validated (pure).

This module replaces the old size×style-only selector. Every relative number in
the report (alpha, beta, R², tracking error, active return, the scenario table,
sector comparison, and the conclusion) is measured *against the primary
benchmark*, so a wrong benchmark corrupts the whole comparative core. The old
selector failed on two whole classes of fund:

* small-cap active funds (ARTSX) got an S&P SmallCap 600 proxy (IJT) when such
  funds overwhelmingly benchmark the **Russell 2000** family (IWM / IWO), and
* international funds (WCM) got MSCI **EAFE** (EFA) from a crude first-substring
  scan when their benchmark is MSCI **ACWI ex USA** (ACWX) — because *region was
  never resolved before size and style*.

The fix is a strict four-layer resolver whose final answer is **validated
against the fund's own returns**, so a metadata mistake cannot survive to the
report:

  Layer 0  registry     known-benchmark ground truth (data/benchmark_registry.json)
  Layer 1  category      the fund industry's own classification string
  Layer 2  holdings      region from foreign-issue share, tier from weighted-median cap
  Layer 3  empirical     R²/tracking-error of the fund vs a candidate pool — validates,
                         auto-switches within region, or flags a cross-region conflict

Hard rules (see README §Benchmark resolver): no silent SPY default ever
(unresolved → VTI + UNRESOLVED flag); region before size/style; every key
normalized; registry beats inference, empirical beats both; every resolution
carries a machine-readable trace; deterministic.

Purity: this module imports no provider and does no network I/O. Layer 3 needs
return series, which are supplied by an injected ``returns_fetcher`` callable —
the engine wires it to the market-data provider, tests pass synthetic series.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from . import paths
from .benchmarks import (  # reuse the proven, still-correct cap-tier primitives
    DEFAULT_CAP_TIER_BOUNDS,
    SAME_INDEX_GROUPS,
    Benchmark,
    _fmt_cap,
    classify_cap,
    weighted_median,
)

log = logging.getLogger(__name__)

# --- flags (the loud events) -------------------------------------------------

FLAG_UNRESOLVED = "UNRESOLVED"                    # nothing resolvable → VTI, never SPY
FLAG_UNVALIDATED = "UNVALIDATED"                  # Layer 3 skipped (too little history)
FLAG_METADATA_CONFLICT = "METADATA_CONFLICT"      # returns track a different-region index
FLAG_AUTO_SWITCH = "AUTO_SWITCH"                  # Layer 3 switched within region
FLAG_PROXY_GAP = "PROXY_GAP"                       # proxy is an approximation (SMID→VXF)
FLAG_UNSUPPORTED = "UNSUPPORTED_ASSET_CLASS"       # bond/allocation → equity metrics suppressed
FLAG_DEGENERATE = "DEGENERATE_SELF"               # fund IS its own index → self-benchmark

# Region is the mandatory top axis (R2).
REGIONS = ("us", "intl", "global", "sector", "bond")

# Ordering for "within one step" plausibility checks (Layer 3).
_TIER_ORDER = ["micro", "small", "smid", "mid", "large", "total_market"]
_STYLE_ORDER = ["value", "blend", "growth"]

RELATIVE_PATH_MATRIX = "fund_analyzer/data/benchmark_matrix.json"
RELATIVE_PATH_REGISTRY = "fund_analyzer/data/benchmark_registry.json"

#: Human index names for the extra same-tier candidate ETFs (Vanguard/CRSP,
#: Schwab/Dow-Jones, Dow) so the evidence table reads clearly, not as tickers.
_CANDIDATE_NAMES: dict[str, str] = {
    "VTV": "CRSP US Large Value", "VV": "CRSP US Large", "VUG": "CRSP US Large Growth",
    "VOE": "CRSP US Mid Value", "VO": "CRSP US Mid", "VOT": "CRSP US Mid Growth",
    "VBR": "CRSP US Small Value", "VB": "CRSP US Small", "VBK": "CRSP US Small Growth",
    "SCHV": "Dow Jones US Large Value", "SCHX": "Dow Jones US Large", "SCHG": "Dow Jones US Large Growth",
    "SCHM": "Dow Jones US Mid", "SCHA": "Dow Jones US Small",
    "IWB": "Russell 1000", "DIA": "Dow Jones Industrial Average",
}

# Known non-US exchange suffixes (yfinance style), for the holdings-region
# fallback only (Layer 2). A curated set avoids misreading US class shares
# ("BRK.B") as foreign. Not exhaustive — Layer 3 validates region regardless.
_FOREIGN_SUFFIXES = frozenset({
    "L", "PA", "AS", "BR", "MI", "MC", "DE", "F", "SW", "VI", "ST", "HE", "OL",
    "CO", "LS", "IR", "AT", "WA", "PR", "SI", "HK", "SS", "SZ", "T", "KS", "KQ",
    "TW", "TWO", "BO", "NS", "JK", "BK", "KL", "AX", "NZ", "TO", "V", "SA", "MX",
    "IL", "TA", "JO", "SR", "QA", "KW", "IS",
})
_SUFFIX_RE = re.compile(r"\.([A-Za-z]{1,3})$")


# --- data loading (malformed → defaults + log, never crash: §4) --------------

_DEFAULT_MATRIX: dict[str, Any] | None = None
_DEFAULT_REGISTRY: dict[str, Any] | None = None


def _read_json(path: Any) -> dict[str, Any] | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        log.warning("benchmark data file not found: %s", path)
    except Exception:  # noqa: BLE001 — malformed JSON must not crash resolution
        log.warning("benchmark data file unreadable: %s", path, exc_info=True)
    return None


def load_matrix(path: Any | None = None, override: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load the benchmark matrix, deep-merging any config override on top."""
    global _DEFAULT_MATRIX
    if path is not None:
        base = _read_json(path) or {}
    else:
        if _DEFAULT_MATRIX is None:
            _DEFAULT_MATRIX = _read_json(paths.bundled_data_path(RELATIVE_PATH_MATRIX)) or {}
        base = _DEFAULT_MATRIX
    if override:
        return _deep_merge(base, override)
    return base


def load_registry(path: Any | None = None) -> dict[str, Any]:
    """Load the known-benchmark registry (ticker → declared benchmark)."""
    global _DEFAULT_REGISTRY
    if path is not None:
        return _read_json(path) or {}
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = _read_json(paths.bundled_data_path(RELATIVE_PATH_REGISTRY)) or {}
    return _DEFAULT_REGISTRY


def _deep_merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


# --- normalization (R3: normalize every key at the boundary) -----------------


def _norm(text: Any) -> str:
    return str(text or "").strip().lower()


def _norm_tier(tier: Any) -> str | None:
    t = _norm(tier)
    return t if t in _TIER_ORDER or t in ("equal_weight",) else None


def _norm_style(style: Any) -> str | None:
    s = _norm(style)
    return s if s in _STYLE_ORDER else None


def _norm_region(region: Any) -> str | None:
    r = _norm(region)
    return r if r in REGIONS else None


# --- category parsing → (region, tier, style) with region FIRST (R2) ---------

# Region patterns — checked before size/style. Order matters: emerging/world
# before the plain "foreign"/"intl" words.
_REGION_PATTERNS: list[tuple[str, str]] = [
    (r"\bbond\b|fixed income|\bincome\b|municipal|\bmuni\b|treasury|\btips\b|aggregate", "bond"),
    (r"diversified emerging|emerging mkts|emerging market|\bemerging\b|\bem\b", "intl"),
    (r"\bworld\b|\bglobal\b", "global"),
    (r"foreign|international|\bintl\b|\bex[\s-]?us\b|ex[\s-]?u\.s\.|overseas|\beafe\b|acwi ex|"
     r"europe|\beuro\b|japan|\bchina\b|\basia\b|pacific|latin|emerging", "intl"),
]

# Region-specific sub-buckets within intl (checked to pick the matrix cell).
_INTL_REGION_KEYS: list[tuple[str, str]] = [
    (r"diversified emerging|emerging", "emerging"),
    (r"europe|\beuro\b", "europe"),
    (r"japan", "japan"),
    (r"\bchina\b|greater china", "china"),
    (r"\basia\b|pacific", "asia"),
    (r"latin", "latam"),
    (r"small[\s/&-]*(cap|mid)|smid", "small"),
]

_TIER_PATTERNS: list[tuple[str, str]] = [
    (r"\bsmid\b|small\s*/?\s*mid|small\s*&\s*mid|small-?mid", "smid"),
    (r"\ball[\s-]?cap\b|multi[\s-]?cap|multicap|flex[\s-]?cap|go[\s-]?anywhere", "smid"),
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

# Sector-name → sector key (for category-string sector detection).
_SECTOR_NAME_PATTERNS: list[tuple[str, str]] = [
    (r"technology|\btech\b|semiconductor|software", "technology"),
    (r"financ|\bbank\b", "financial_services"),
    (r"health|biotech|pharma|medical", "healthcare"),
    (r"energy|oil|gas", "energy"),
    (r"industrial", "industrials"),
    (r"consumer cyclical|consumer discretionary", "consumer_cyclical"),
    (r"consumer defensive|consumer staples", "consumer_defensive"),
    (r"materials|metals|mining|\bgold\b", "basic_materials"),
    (r"utilities", "utilities"),
    (r"communication", "communication_services"),
    (r"real estate|\breit\b", "real_estate"),
]


def parse_category(category: Any) -> dict[str, Any]:
    """Parse a fund-category string into region/tier/style/sector (+ raw).

    Region is resolved first (R2). Returns a dict with keys ``region``,
    ``tier``, ``style``, ``sector``, each ``None`` when absent, plus ``raw``
    and ``equal_weight``. Case-insensitive; tolerant of hyphen/space/slash
    variants and industry shorthand (SMID, Foreign, World, Diversified Emerging
    Mkts, sector names, Equal Weight).
    """
    raw = str(category or "")
    text = _norm(raw)
    if not text:
        return {"region": None, "tier": None, "style": None, "sector": None,
                "raw": raw, "equal_weight": False, "intl_bucket": None}

    region = next((r for pattern, r in _REGION_PATTERNS if re.search(pattern, text)), None)
    sector = next((s for pattern, s in _SECTOR_NAME_PATTERNS if re.search(pattern, text)), None)
    tier = next((t for pattern, t in _TIER_PATTERNS if re.search(pattern, text)), None)
    style = next((s for pattern, s in _STYLE_PATTERNS if re.search(pattern, text)), None)
    equal_weight = bool(re.search(r"equal[\s-]?weight", text))
    intl_bucket = None
    if region == "intl":
        intl_bucket = next((k for pattern, k in _INTL_REGION_KEYS if re.search(pattern, text)), None)

    # A sector category with no size words is a sector fund (region us implied).
    if sector and tier is None and region is None:
        region = "us"
    # US region is implied when a size/style is present but no foreign marker.
    if region is None and (tier or style):
        region = "us"
    return {"region": region, "tier": tier, "style": style, "sector": sector,
            "raw": raw, "equal_weight": equal_weight, "intl_bucket": intl_bucket}


# --- holdings-derived region + tier (Layer 2 fallback) -----------------------


def foreign_share(holdings: Sequence[Mapping[str, Any]] | None) -> tuple[float | None, float]:
    """(us_share, classified_weight) from holdings' listing suffixes.

    ``us_share`` is the weight fraction of holdings that look US-listed (plain
    symbol) among those we could classify; None when nothing is classifiable.
    """
    if not holdings:
        return None, 0.0
    us_w = 0.0
    foreign_w = 0.0
    for row in holdings:
        symbol = str(row.get("symbol") or "")
        weight = row.get("weight") or 0.0
        if "non-equity" in (row.get("flags") or []) or weight <= 0 or not symbol:
            continue
        match = _SUFFIX_RE.search(symbol)
        suffix = match.group(1).upper() if match else None
        if suffix and suffix in _FOREIGN_SUFFIXES:
            foreign_w += float(weight)
        else:
            us_w += float(weight)
    total = us_w + foreign_w
    if total <= 0:
        return None, 0.0
    return us_w / total, total


def holdings_region(holdings: Sequence[Mapping[str, Any]] | None) -> tuple[str | None, str]:
    """Region from foreign-issue share: ≥70% US→us, ≤30% US→intl, else global."""
    us_share, classified = foreign_share(holdings)
    if us_share is None:
        return None, "no classifiable holdings listings"
    if us_share >= 0.70:
        return "us", f"{us_share:.0%} of classifiable holdings are US-listed"
    if us_share <= 0.30:
        return "intl", f"only {us_share:.0%} of classifiable holdings are US-listed"
    return "global", f"{us_share:.0%} US-listed — spans US and non-US"


def holdings_tier(
    holdings: Sequence[Mapping[str, Any]] | None,
    bounds: Mapping[str, float],
    single_tier_threshold: float = 0.60,
    straddle_min: float = 0.25,
) -> tuple[str | None, float | None, dict[str, float]]:
    """Cap tier from weighted-median market cap (+ SMID straddle detection)."""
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
    dominant = max(normalized.values()) if normalized else 0.0
    spanning = sum(1 for s in normalized.values() if s >= straddle_min)
    if dominant < single_tier_threshold and spanning >= 2:
        return "smid", median, normalized
    return point, median, normalized


# --- same-index (degenerate self-benchmark) ----------------------------------


def _same_index(a: str, b: str) -> bool:
    a, b = a.upper(), b.upper()
    if a == b:
        return True
    return any({a, b} <= group for group in SAME_INDEX_GROUPS)


# --- matrix cell resolution --------------------------------------------------


@dataclass
class Cell:
    """A resolved matrix cell: the chosen proxy plus disclosure metadata."""

    proxy: str
    index_name: str
    proxy_gap: bool = False
    extra_candidates: list[str] = field(default_factory=list)
    note: str | None = None


def _pick_family(cell: Mapping[str, Any], family: str) -> tuple[str, str]:
    """(proxy, index_name) for a value/blend/growth cell honoring family choice."""
    if family == "sp" and cell.get("alt"):
        return str(cell["alt"]).upper(), str(cell.get("alt_name") or cell.get("name") or cell["alt"])
    return str(cell["primary"]).upper(), str(cell.get("name") or cell["primary"])


def resolve_cell(
    region: str,
    tier: str | None,
    style: str | None,
    sector: str | None,
    equal_weight: bool,
    intl_bucket: str | None,
    matrix: Mapping[str, Any],
    family: str,
) -> Cell | None:
    """Map (region, tier, style, …) to a matrix cell. Region governs (R2)."""
    style = style or "blend"

    if region == "bond":
        b = matrix.get("bond") or {}
        return Cell(str(b.get("proxy", "AGG")).upper(), str(b.get("name", "US Aggregate Bond")))

    if region == "sector" or (sector and region in (None, "us")):
        sect = (matrix.get("sector") or {}).get(sector or "")
        if sect:
            return Cell(str(sect.get("proxy")).upper(), str(sect.get("name", sector)))
        return None

    if region == "global":
        cell = (matrix.get("global") or {}).get(style) or (matrix.get("global") or {}).get("blend")
        if not cell:
            return None
        proxy, name = _pick_family(cell, family)
        return Cell(proxy, name, extra_candidates=[c.upper() for c in cell.get("candidates", [])])

    if region == "intl":
        intl = matrix.get("intl") or {}
        # region-specific / emerging / small buckets first
        if intl_bucket and intl_bucket in intl:
            sub = intl[intl_bucket]
            cell = sub.get(style) or sub.get("blend") or next(iter(sub.values()), None)
            if cell:
                proxy, name = _pick_family(cell, family)
                return Cell(proxy, name, extra_candidates=[c.upper() for c in cell.get("candidates", [])])
        # default foreign-large → ACWI ex US (modern default), EAFE in the pool
        exus = intl.get("ex_us_total") or {}
        cell = exus.get(style) or exus.get("blend")
        if cell:
            proxy, name = _pick_family(cell, family)
            return Cell(proxy, name, extra_candidates=[c.upper() for c in cell.get("candidates", [])])
        return None

    # region == "us"
    us = matrix.get("us") or {}
    if equal_weight and "equal_weight" in us:
        cell = us["equal_weight"].get("blend")
        if cell:
            proxy, name = _pick_family(cell, family)
            return Cell(proxy, name)
    tier = tier or "total_market"
    tier_row = us.get(tier) or {}
    cell = tier_row.get(style) or tier_row.get("blend")
    if not cell and tier != "total_market":
        # unknown tier → total market (never large-cap; R1)
        cell = (us.get("total_market") or {}).get("blend")
    if not cell:
        return None
    proxy, name = _pick_family(cell, family)
    return Cell(
        proxy, name,
        proxy_gap=bool(cell.get("proxy_gap")),
        extra_candidates=[c.upper() for c in cell.get("candidates", [])],
        note=cell.get("note"),
    )


# --- candidate pool (for Layer 3) --------------------------------------------


def _proxy_index(matrix: Mapping[str, Any], family: str) -> dict[str, dict[str, Any]]:
    """Reverse map: proxy symbol → {region, tier, style, name} across the matrix.

    Used to judge the metadata-plausibility of a Layer 3 empirical winner.
    """
    index: dict[str, dict[str, Any]] = {}

    def add(symbol: str, region: str, tier: str | None, style: str | None, name: str) -> None:
        symbol = symbol.upper()
        index.setdefault(symbol, {"region": region, "tier": tier, "style": style, "name": name})

    for tier, row in (matrix.get("us") or {}).items():
        for style, cell in row.items():
            if not isinstance(cell, Mapping):
                continue
            t = None if tier == "equal_weight" else tier
            s = style if style in _STYLE_ORDER else "blend"
            if cell.get("primary"):
                add(str(cell["primary"]), "us", t, s, str(cell.get("name", cell["primary"])))
            if cell.get("alt"):
                add(str(cell["alt"]), "us", t, s, str(cell.get("alt_name") or cell.get("name") or cell["alt"]))
            # additional same-tier index families (Russell/S&P/CRSP/Schwab/…),
            # so Layer 3 can validate against the full family set, not one index.
            for extra in cell.get("candidates", []):
                add(str(extra), "us", t, s, _CANDIDATE_NAMES.get(str(extra).upper(), str(extra)))
    for bucket, row in (matrix.get("intl") or {}).items():
        for style, cell in row.items():
            if not isinstance(cell, Mapping):
                continue
            for sym in [cell.get("primary"), cell.get("alt"), *cell.get("candidates", [])]:
                if sym:
                    add(str(sym), "intl", "large", None, str(cell.get("name", sym)))
    for style, cell in (matrix.get("global") or {}).items():
        if isinstance(cell, Mapping):
            for sym in [cell.get("primary"), cell.get("alt"), *cell.get("candidates", [])]:
                if sym:
                    add(str(sym), "global", None, None, str(cell.get("name", sym)))
    for region, anchor in (matrix.get("anchors") or {}).items():
        if isinstance(anchor, Mapping) and anchor.get("proxy"):
            add(str(anchor["proxy"]), region if region in REGIONS else "us",
                "total_market" if region == "us" else None, "blend", str(anchor.get("name", anchor["proxy"])))
    return index


def build_candidate_pool(
    fund: str,
    chosen: str,
    stated: str | None,
    region: str,
    tier: str | None,
    style: str | None,
    matrix: Mapping[str, Any],
    family: str,
    extra: Sequence[str] = (),
    cap: int = 18,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Chosen + stated + broad anchors + tier/style-nearest same-region proxies.

    Ordering matters because of the cap: chosen/stated/extra first, then the
    three broad anchors (VTI/ACWX/ACWI) — ALWAYS kept so a cross-region winner
    can surface as METADATA_CONFLICT — then same-region proxies ordered by how
    close their tier/style is to the chosen cell (so real switch candidates like
    a small-blend beside a small-growth pick survive the cap). Same-index-as-fund
    symbols are dropped: a fund can't be fairly benchmarked against its own index.
    """
    proxy_index = _proxy_index(matrix, family)
    ordered: list[str] = []

    def push(sym: str | None) -> None:
        if not sym:
            return
        sym = sym.upper()
        # drop exact dupes, the fund's own index, and same-index duplicates
        # (SPY vs IVV, IWM vs VTWO) so the pool spans DISTINCT indexes.
        if sym in ordered or _same_index(sym, fund) or any(_same_index(sym, e) for e in ordered):
            return
        ordered.append(sym)

    push(chosen)
    push(stated)
    for sym in extra:
        push(sym)
    # broad anchors — always present for the cross-region conflict check
    for anchor_region in ("us", "intl", "global"):
        anchor = (matrix.get("anchors") or {}).get(anchor_region) or {}
        push(anchor.get("proxy"))
    # same-region proxies, nearest tier/style first (primary family before alt)
    region_syms = [(sym, info) for sym, info in proxy_index.items() if info["region"] == region]

    def nearness(item: tuple[str, dict[str, Any]]) -> tuple[int, int, str]:
        sym, info = item
        return (_steps(_TIER_ORDER, tier, info.get("tier")),
                _steps(_STYLE_ORDER, style, info.get("style")), sym)

    for sym, _info in sorted(region_syms, key=nearness):
        push(sym)
    return ordered[:cap], proxy_index


# --- Layer 3: empirical validation (pure) ------------------------------------


@dataclass
class CandidateScore:
    symbol: str
    index_name: str
    r_squared: float | None
    tracking_error: float | None
    observations: int
    plausible: bool


def _fit(fund_returns: Any, cand_returns: Any, min_obs: int, periods: int = 52) -> tuple[float | None, float | None, int]:
    """(R², annualized tracking error, n) over the common window; pure numpy."""
    import numpy as np
    import pandas as pd

    if fund_returns is None or cand_returns is None:
        return None, None, 0
    df = pd.concat(
        [pd.Series(fund_returns).rename("f"), pd.Series(cand_returns).rename("c")],
        axis=1,
    ).dropna()
    n = len(df)
    if n < min_obs:
        return None, None, n
    f = df["f"].to_numpy(dtype=float)
    c = df["c"].to_numpy(dtype=float)
    if np.std(f) < 1e-12 or np.std(c) < 1e-12:
        return None, None, n
    r = float(np.corrcoef(f, c)[0][1])
    te = float(np.std(f - c, ddof=1) * (periods ** 0.5))
    return r * r, te, n


def _steps(order: list[str], a: str | None, b: str | None) -> int:
    """Distance between two enum values on ``order``; None → compatible (0)."""
    if a is None or b is None or a not in order or b not in order:
        return 0
    return abs(order.index(a) - order.index(b))


def _plausible(chosen_region: str, chosen_tier: str | None, chosen_style: str | None,
               cand: Mapping[str, Any]) -> bool:
    """A candidate is metadata-plausible if same region and tier/style ≤1 step."""
    if cand.get("region") != chosen_region:
        return False
    return (_steps(_TIER_ORDER, chosen_tier, cand.get("tier")) <= 1
            and _steps(_STYLE_ORDER, chosen_style, cand.get("style")) <= 1)


# --- resolution result -------------------------------------------------------


@dataclass
class TraceLayer:
    layer: str      # registry | category | holdings | matrix | validation | override
    input: Any
    verdict: str
    detail: str


@dataclass
class BenchmarkResolution:
    """The final, traceable, empirically-checked benchmark decision."""

    fund: str
    primary: str
    primary_name: str
    region: str
    tier: str | None
    style: str | None
    region_source: str
    tier_source: str
    style_source: str
    stated: str | None = None
    stated_name: str | None = None
    secondary: str | None = None
    secondary_name: str | None = None
    flags: list[str] = field(default_factory=list)
    disclosures: list[str] = field(default_factory=list)
    candidates: list[CandidateScore] = field(default_factory=list)
    trace: list[TraceLayer] = field(default_factory=list)
    median_cap: float | None = None
    validated: bool = False
    #: Set when the fund IS its own index (QQQ→Nasdaq-100): the ticker/index the
    #: primary was substituted AWAY from, so downstream consumers can suppress
    #: like-for-like comparisons structurally rather than parsing a disclosure.
    self_index: str | None = None
    self_index_name: str | None = None

    @property
    def degenerate(self) -> bool:
        """The fund is its own benchmark — relative-allocation/-cost are void (§2.3)."""
        return FLAG_DEGENERATE in self.flags

    @property
    def asset_class(self) -> str:
        """The resolved asset class (§2.2). Bond mandates map to an aggregate
        bond reference, not an equity one, and equity-only analytics stay
        suppressed for them (FLAG_UNSUPPORTED)."""
        if self.region == "bond":
            return "fixed income"
        return "equity"

    @property
    def currency_treatment(self) -> str:
        """Whether the benchmark PROXY carries foreign-currency exposure (§2.2).

        The app's international proxies (VXUS/IEFA/VEA/VWO/ACWX/VT) are all
        *unhedged*, so an international comparison is currency-exposed. A fund
        that hedges its currency, compared to an unhedged proxy, is a silent
        mismatch — disclosed here rather than left implicit.
        """
        if self.region in ("intl", "global"):
            return "unhedged (USD-denominated proxy, foreign-currency exposed)"
        return "single-currency (USD)"

    @property
    def currency_mismatch_possible(self) -> bool:
        """International comparison → the hedged/unhedged basis may differ."""
        return self.region in ("intl", "global")

    # -- consumers -----------------------------------------------------------

    def benchmarks(self, max_benchmarks: int = 3) -> list[Benchmark]:
        """Ordered Benchmark list for the report — primary first (drives metrics)."""
        picks: list[Benchmark] = []
        picks.append(Benchmark(self.primary, self._primary_rationale(), "primary"))
        if self.stated and not _same_index(self.stated, self.primary) and not _same_index(self.stated, self.fund):
            picks.append(Benchmark(
                self.stated,
                f"stated/prospectus benchmark ({self.stated_name or self.stated}), shown for the like-for-stated comparison",
                "stated",
            ))
        if self.secondary and all(not _same_index(self.secondary, p.symbol) for p in picks) \
                and not _same_index(self.secondary, self.fund):
            picks.append(Benchmark(
                self.secondary,
                f"{self.secondary_name or self.secondary}, broad-market context (not the like-for-like peer)",
                "secondary",
            ))
        return picks[:max_benchmarks]

    def _primary_rationale(self) -> str:
        bits = [f"{self.primary_name} — {self.region}"]
        if self.tier:
            bits[0] += f"/{self.tier}"
        if self.style:
            bits[0] += f"/{self.style}"
        if FLAG_AUTO_SWITCH in self.flags:
            bits.append("selected empirically (fund returns track it best)")
        if FLAG_METADATA_CONFLICT in self.flags:
            bits.append("empirical winner across a region boundary — see conflict note")
        if self.validated and FLAG_AUTO_SWITCH not in self.flags:
            bits.append("validated against fund returns")
        return "; ".join(bits)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fund": self.fund,
            "primary": self.primary, "primary_name": self.primary_name,
            "stated": self.stated, "stated_name": self.stated_name,
            "secondary": self.secondary, "secondary_name": self.secondary_name,
            "region": self.region, "tier": self.tier, "style": self.style,
            "region_source": self.region_source, "tier_source": self.tier_source,
            "style_source": self.style_source,
            "flags": list(self.flags), "disclosures": list(self.disclosures),
            "validated": self.validated, "median_cap": self.median_cap,
            "degenerate": self.degenerate,
            "self_index": self.self_index, "self_index_name": self.self_index_name,
            "asset_class": self.asset_class,
            "currency_treatment": self.currency_treatment,
            "currency_mismatch_possible": self.currency_mismatch_possible,
            "candidates": [
                {"symbol": c.symbol, "index_name": c.index_name, "r_squared": c.r_squared,
                 "tracking_error": c.tracking_error, "observations": c.observations,
                 "plausible": c.plausible}
                for c in self.candidates
            ],
            "trace": [
                {"layer": t.layer, "input": t.input, "verdict": t.verdict, "detail": t.detail}
                for t in self.trace
            ],
        }


# --- configuration bundle ----------------------------------------------------


@dataclass
class ResolverConfig:
    matrix: Mapping[str, Any]
    registry: Mapping[str, Any]
    family: str = "russell"
    cap_tier_bounds: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_CAP_TIER_BOUNDS))
    validation_margin: float = 0.03
    validation_min_obs: int = 52

    @classmethod
    def from_config(cls, config: Any) -> "ResolverConfig":
        """Build from the app Config (malformed keys fall back safely)."""
        registry = load_registry(getattr(config, "benchmark_registry_path", None) or None)
        matrix = load_matrix(override=getattr(config, "benchmark_matrix", None) or None)
        family = _norm(getattr(config, "benchmark_family", "russell")) or "russell"
        if family not in ("russell", "sp"):
            family = "russell"
        try:
            margin = float(getattr(config, "validation_margin", 0.03))
        except (TypeError, ValueError):
            margin = 0.03
        try:
            min_obs = int(getattr(config, "validation_min_obs", 52))
        except (TypeError, ValueError):
            min_obs = 52
        bounds = {**DEFAULT_CAP_TIER_BOUNDS, **(getattr(config, "cap_tier_bounds", None) or {})}
        return cls(matrix=matrix, registry=registry, family=family,
                   cap_tier_bounds=bounds, validation_margin=margin, validation_min_obs=min_obs)


# --- the resolver ------------------------------------------------------------


def resolve(
    fund: str,
    meta: Mapping[str, Any] | None = None,
    holdings: Sequence[Mapping[str, Any]] | None = None,
    *,
    override: Sequence[str] | None = None,
    config: ResolverConfig | None = None,
    returns_fetcher: Callable[[str], Any] | None = None,
) -> BenchmarkResolution:
    """Resolve the benchmark through all four layers, returning a full trace.

    ``returns_fetcher(symbol) -> weekly-total-return Series | None`` powers
    Layer 3; when None (or history too short) validation is skipped and the
    result carries ``UNVALIDATED``. Manual ``override`` outranks everything but
    still runs (and prints) the validation table so a poor override is visible.
    """
    fund = fund.upper()
    cfg = config or ResolverConfig(matrix=load_matrix(), registry=load_registry())
    meta = dict(meta or {})
    trace: list[TraceLayer] = []

    # -- manual override: highest priority, skips auto-switch (§3) ------------
    if override:
        picks = [s.upper() for s in override if s]
        primary = picks[0] if picks else "VTI"
        pidx = _proxy_index(cfg.matrix, cfg.family)
        info = pidx.get(primary, {})
        res = BenchmarkResolution(
            fund=fund, primary=primary, primary_name=str(info.get("name", primary)),
            region=info.get("region", "us"), tier=info.get("tier"), style=info.get("style"),
            region_source="manual override", tier_source="manual override", style_source="manual override",
            secondary=picks[1] if len(picks) > 1 else None,
        )
        res.trace.append(TraceLayer("override", list(override), primary, "benchmarks set in configuration; auto-switch disabled but validation still shown"))
        _run_validation(res, fund, primary, res.region, res.tier, res.style,
                        build_candidate_pool(fund, primary, None, res.region, res.tier, res.style,
                                             cfg.matrix, cfg.family, picks[1:])[0],
                        cfg, returns_fetcher, switch_mode="none")
        return res

    region = tier = style = None
    region_src = tier_src = style_src = "unresolved"
    stated = stated_name = None
    extra_candidates: list[str] = []
    median_cap = None
    cell: Cell | None = None
    signal_found = True  # registry path always resolves; overwritten in inference
    from_registry = False

    # -- Layer 0: registry (ground truth) ------------------------------------
    entry = cfg.registry.get(fund) or cfg.registry.get(fund.upper())
    if isinstance(entry, Mapping):
        from_registry = True
        region = _norm_region(entry.get("region")) or "us"
        tier = _norm_tier(entry.get("tier"))
        style = _norm_style(entry.get("style"))
        primary = str(entry.get("primary_proxy") or entry.get("stated_proxy") or "").upper()
        stated = str(entry.get("stated_proxy") or "").upper() or None
        stated_name = entry.get("stated_index")
        region_src = tier_src = style_src = "registry (declared)"
        pidx = _proxy_index(cfg.matrix, cfg.family)
        primary_name = str(entry.get("style_index") or entry.get("stated_index")
                           or pidx.get(primary, {}).get("name") or primary)
        cell = Cell(primary, primary_name)
        trace.append(TraceLayer(
            "registry", fund, primary,
            f"declared: stated={entry.get('stated_index')} (proxy {stated}), "
            f"primary proxy {primary}; as_of {entry.get('as_of')}. Layers 1–2 skipped.",
        ))
    else:
        trace.append(TraceLayer("registry", fund, "miss", "not in known-benchmark registry; inferring"))

        # -- Layer 1: category mapping ---------------------------------------
        parsed = parse_category(meta.get("category"))
        signal_found = bool(parsed["region"] or parsed["tier"] or parsed["style"] or parsed["sector"])
        cat_region = parsed["region"]
        if parsed["sector"]:
            region = "sector"
            region_src = f"category sector name '{parsed['raw']}'"
        elif cat_region:
            region = cat_region
            region_src = f"category '{parsed['raw']}'"
        if parsed["tier"]:
            tier, tier_src = parsed["tier"], f"category '{parsed['raw']}'"
        if parsed["style"]:
            style, style_src = parsed["style"], f"category '{parsed['raw']}'"
        cat_verdict = f"region={region or '—'} tier={tier or '—'} style={style or '—'} sector={parsed['sector'] or '—'}"
        trace.append(TraceLayer("category", parsed["raw"] or None,
                                cat_verdict, "parsed the fund industry's own classification"))

        # -- Layer 2: holdings fallback (only for what category left open) ----
        h_region, h_region_detail = holdings_region(holdings)
        h_tier, median_cap, buckets = holdings_tier(holdings, cfg.cap_tier_bounds)
        h_verdict = f"region={h_region or '—'} tier={h_tier or '—'}"
        used_holdings = []
        if region is None and h_region:
            region, region_src = h_region, f"holdings ({h_region_detail})"
            used_holdings.append("region")
        # tier: prefer holdings on conflict (R4), fill when category silent
        if h_tier and region in ("us", None):
            if tier is None:
                tier, tier_src = h_tier, f"holdings-weighted median cap {_fmt_cap(median_cap)}"
                used_holdings.append("tier")
            elif h_tier != tier and h_tier != "smid":
                conflict = f"category said {tier}, holdings say {h_tier}"
                tier, tier_src = h_tier, f"holdings override ({_fmt_cap(median_cap)}); {conflict}"
                used_holdings.append("tier(conflict→holdings)")
        if style is None and region == "us":
            style, style_src = "blend", "unresolved → tier blend (R3)"
        signal_found = signal_found or bool(used_holdings)
        trace.append(TraceLayer("holdings", h_verdict,
                                ",".join(used_holdings) or "not needed",
                                f"{h_region_detail}; median cap {_fmt_cap(median_cap)}"))

        if region is None:
            region, region_src = "us", "defaulted (no region signal)"

        parsed_for_cell = parse_category(meta.get("category"))
        cell = resolve_cell(region, tier, style, parsed["sector"],
                            parsed["equal_weight"], parsed_for_cell["intl_bucket"],
                            cfg.matrix, cfg.family)

    # -- assemble the metadata choice ----------------------------------------
    res = BenchmarkResolution(
        fund=fund, primary="VTI", primary_name="CRSP US Total Market",
        region=region or "us", tier=tier, style=style,
        region_source=region_src, tier_source=tier_src, style_source=style_src,
        stated=stated, stated_name=stated_name, median_cap=median_cap, trace=trace,
    )

    if cell is None:
        # Nothing resolvable — loud fallback to total market, NEVER SPY (R1).
        anchor = (cfg.matrix.get("anchors") or {}).get("us") or {}
        res.primary = str(anchor.get("proxy", "VTI")).upper()
        res.primary_name = str(anchor.get("name", "CRSP US Total Market"))
        res.flags.append(FLAG_UNRESOLVED)
        res.disclosures.append(
            f"Benchmark UNRESOLVED — no registry entry, no parseable category, no usable "
            f"holdings; falling back to total market ({res.primary}), never a large-cap default."
        )
        res.trace.append(TraceLayer("matrix", f"{region}/{tier}/{style}", res.primary, "no cell — UNRESOLVED fallback to total market"))
    else:
        res.primary = cell.proxy
        res.primary_name = cell.index_name
        if cell.proxy_gap:
            res.flags.append(FLAG_PROXY_GAP)
            res.disclosures.append(
                f"PROXY_GAP — {cell.index_name}: {cell.note or 'no exact single-ETF proxy exists'}."
            )
        extra_candidates = cell.extra_candidates
        res.trace.append(TraceLayer("matrix", f"{res.region}/{tier or '—'}/{style or '—'}",
                                    f"{cell.proxy} ({cell.index_name})",
                                    "mapped region→tier→style through the matrix"))
        # No real signal anywhere → the total-market default fired. Loud, not
        # silent: flag UNRESOLVED even though the target (VTI) is correct (R1).
        if not signal_found:
            res.flags.append(FLAG_UNRESOLVED)
            res.disclosures.append(
                f"Benchmark UNRESOLVED — no registry entry, no parseable category, no usable "
                f"holdings cap data; using total market ({res.primary}), never a large-cap default."
            )

    # bond/allocation → suppress equity metrics, loud flag (§2)
    if res.region == "bond":
        res.flags.append(FLAG_UNSUPPORTED)
        res.disclosures.append(
            f"UNSUPPORTED_ASSET_CLASS — this is a bond/allocation mandate; equity-only "
            f"relative metrics are suppressed and {res.primary} ({res.primary_name}) is shown for context."
        )

    # secondary broad-market context (labeled context-not-peer); not for bonds
    if res.region != "bond":
        anchor = (cfg.matrix.get("anchors") or {}).get(res.region if res.region in ("us", "intl", "global") else "us") or {}
        sec = str(anchor.get("proxy", "VTI")).upper()
        if not _same_index(sec, res.primary) and not _same_index(sec, fund):
            res.secondary, res.secondary_name = sec, str(anchor.get("name", sec))

    # degenerate self-benchmark: fund IS its own index → substitute primary
    if _same_index(res.primary, fund):
        substitute = res.secondary or ("IVV" if _same_index("VTI", fund) else "VTI")
        # Record the self-index STRUCTURALLY (flag + fields), not just as prose:
        # the allocation/cost sections read this to suppress like-for-like
        # comparisons instead of silently benchmarking the fund against itself.
        res.flags.append(FLAG_DEGENERATE)
        res.self_index = res.primary
        res.self_index_name = res.primary_name
        res.disclosures.append(
            f"{fund} tracks its own index ({res.primary_name}), which is its own benchmark; "
            "relative-allocation and relative-cost analysis are not applicable. "
            f"{substitute} is shown for broad-market context only, not as a like-for-like benchmark."
        )
        res.trace.append(TraceLayer("matrix", res.primary, substitute, "degenerate self-benchmark substituted"))
        res.primary = substitute
        pidx = _proxy_index(cfg.matrix, cfg.family)
        res.primary_name = str(pidx.get(substitute, {}).get("name", substitute))
        if res.secondary and _same_index(res.secondary, res.primary):
            res.secondary = res.secondary_name = None

    # -- Layer 3: empirical validation ---------------------------------------
    if res.region != "bond":
        pool, _ = build_candidate_pool(fund, res.primary, res.stated, res.region,
                                       res.tier, res.style, cfg.matrix, cfg.family, extra_candidates)
        # The full validation margin protects a pick that metadata actually
        # supports. When style/tier were merely DEFAULTED (no registry entry,
        # no category signal — style fell back to blend, or intl tier stayed
        # unresolved), the initial pick is a guess and must not out-stick the
        # empirical best: shrink the margin to a noise floor (audit F-4 — this
        # is how FCNTX kept SPY while IVW/VUG/IWF all fit better).
        low_confidence = (not from_registry) and (
            "unresolved" in (style_src or "") or style is None or tier is None
        )
        # Registry declarations aren't second-guessed on a marginal same-region
        # edge, but a cross-region conflict is always caught (conflict_only).
        _run_validation(res, fund, res.primary, res.region, res.tier, res.style,
                        pool, cfg, returns_fetcher,
                        switch_mode="conflict_only" if from_registry else "full",
                        low_confidence=low_confidence)
    return res


def _run_validation(
    res: BenchmarkResolution,
    fund: str,
    chosen: str,
    region: str,
    tier: str | None,
    style: str | None,
    pool: Sequence[str],
    cfg: ResolverConfig,
    returns_fetcher: Callable[[str], Any] | None,
    switch_mode: str = "full",
    low_confidence: bool = False,
) -> None:
    """Run Layer 3 in place: fill candidates, apply the decision rules, set flags.

    ``switch_mode`` governs how empirical evidence may move the primary:
      * ``full``          — inferred choice: same-region auto-switch (rule b) and
                            cross-region conflict (rule c) both active.
      * ``conflict_only`` — registry-declared (human-verified) choice: NOT
                            second-guessed on a marginal same-region edge, but a
                            genuine cross-region conflict is still caught (rule c).
      * ``none``          — manual override: never switched, poor fit disclosed.

    ``low_confidence`` shrinks the keep-the-initial margin to a noise floor
    when the metadata pick was a default (blend/unresolved), so the empirical
    best wins unless the race is a statistical tie.
    """
    if returns_fetcher is None:
        res.flags.append(FLAG_UNVALIDATED)
        res.trace.append(TraceLayer("validation", list(pool), "skipped", "no return history available (UNVALIDATED)"))
        return

    fund_returns = returns_fetcher(fund)
    proxy_index = _proxy_index(cfg.matrix, cfg.family)
    scored: list[CandidateScore] = []
    for sym in pool:
        info = proxy_index.get(sym, {"region": region, "tier": None, "style": None, "name": sym})
        r2, te, n = _fit(fund_returns, returns_fetcher(sym), cfg.validation_min_obs)
        scored.append(CandidateScore(
            symbol=sym, index_name=str(info.get("name", sym)), r_squared=r2,
            tracking_error=te, observations=n,
            plausible=_plausible(region, tier, style, info),
        ))
    # sort by R² desc, then symbol (determinism); unscored (None) last
    scored.sort(key=lambda c: (c.r_squared is None, -(c.r_squared or 0.0), c.symbol))
    res.candidates = scored

    valid = [c for c in scored if c.r_squared is not None]
    if not valid:
        res.flags.append(FLAG_UNVALIDATED)
        res.trace.append(TraceLayer("validation", list(pool), "insufficient history",
                                    f"<{cfg.validation_min_obs} common weekly obs for every candidate (UNVALIDATED)"))
        return

    best = valid[0]
    chosen_score = next((c for c in valid if _same_index(c.symbol, chosen)), None)
    if chosen_score is None:
        # chosen proxy itself lacked history; treat best as reference
        chosen_score = best

    margin = cfg.validation_margin
    if low_confidence and switch_mode == "full":
        margin = min(margin, 0.005)  # defaulted metadata → only a tie protects it
    gap = (best.r_squared or 0.0) - (chosen_score.r_squared or 0.0)

    if best.symbol == chosen_score.symbol or gap <= margin:
        res.validated = True
        res.trace.append(TraceLayer(
            "validation", f"{len(valid)} candidates",
            f"validated {chosen} (R²={_r(chosen_score.r_squared)})",
            f"within {margin:.2f} of the best candidate {best.symbol} (R²={_r(best.r_squared)})"
            + (" [low-confidence metadata: tightened margin]" if margin < cfg.validation_margin else ""),
        ))
        return

    # a different candidate wins by more than the margin.
    if switch_mode == "none":
        # manual override: never switch, but disclose the poor fit (§3).
        res.validated = True
        res.disclosures.append(
            f"Your override {chosen} (R²={_r(chosen_score.r_squared)}) fits worse than "
            f"{best.symbol} ({best.index_name}, R²={_r(best.r_squared)}); kept per manual override."
        )
        res.trace.append(TraceLayer("validation", best.symbol, f"kept override {chosen}",
                                    "auto-switch disabled for manual overrides"))
        return

    if not best.plausible:
        # rule (c): the empirical winner is a different region → conflict. This
        # fires in BOTH full and conflict_only modes — it is the WCM failure mode
        # (returns catching a wrong-region benchmark) and must never be silenced.
        res.flags.append(FLAG_METADATA_CONFLICT)
        res.validated = True
        res.disclosures.append(
            f"METADATA_CONFLICT — metadata says {region}"
            f"{('/' + tier) if tier else ''}{('/' + style) if style else ''} → {chosen} "
            f"(R²={_r(chosen_score.r_squared)}), but the fund's returns track {best.symbol} "
            f"({best.index_name}, R²={_r(best.r_squared)}), a different region. Using the empirical "
            f"winner as primary and printing both verdicts."
        )
        res.trace.append(TraceLayer("validation", chosen, f"conflict → {best.symbol}",
                                    f"empirical winner crosses region boundary (+{gap:.2f} R²)"))
        res.primary = best.symbol
        res.primary_name = best.index_name
        return

    # best is plausible (same region), beats the chosen by more than the margin.
    if switch_mode == "conflict_only":
        # registry-declared primary: don't second-guess a human declaration on a
        # marginal same-region edge — keep it, but note the closer-fitting peer.
        res.validated = True
        res.disclosures.append(
            f"Declared benchmark {chosen} kept; a same-region candidate {best.symbol} "
            f"({best.index_name}) fits marginally better (R²={_r(best.r_squared)} vs "
            f"{_r(chosen_score.r_squared)}) but the registry declaration is authoritative."
        )
        res.trace.append(TraceLayer("validation", chosen, f"kept declared {chosen}",
                                    f"same-region {best.symbol} +{gap:.2f} R² but registry is authoritative"))
        return

    # rule (b): inferred choice → auto-switch within region.
    res.flags.append(FLAG_AUTO_SWITCH)
    res.validated = True
    res.disclosures.append(
        f"Selected empirically: fund returns track {best.symbol} ({best.index_name}, "
        f"R²={_r(best.r_squared)}) far better than the initial choice {chosen} "
        f"(R²={_r(chosen_score.r_squared)}) — switched."
    )
    res.trace.append(TraceLayer("validation", chosen, f"auto-switch → {best.symbol}",
                                f"same region, +{gap:.2f} R² over margin {margin:.2f}"))
    res.primary = best.symbol
    res.primary_name = best.index_name


def _r(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"
