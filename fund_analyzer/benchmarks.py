"""Benchmark auto-selection (pure, §3).

Every relative number in the report — alpha, beta, tracking error, active
return, fund-vs-benchmark valuation — is only as meaningful as the benchmark
behind it. So selection is never silent: each pick carries a one-line
rationale that the report prints verbatim, and the caller can override it
entirely from config.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

#: The default broad-market reference for US equity funds.
BROAD_DEFAULT = "SPY"

#: Secondary used when the fund IS the broad benchmark (§3.3) — comparing a
#: fund to itself yields beta 1 / R² 1, which is noise dressed as insight.
BROAD_ALTERNATE = "IWM"

#: Yahoo sector-key → sector SPDR, for sector funds.
SECTOR_ETFS: dict[str, str] = {
    "technology": "XLK",
    "financial_services": "XLF",
    "healthcare": "XLV",
    "energy": "XLE",
    "industrials": "XLI",
    "consumer_cyclical": "XLY",
    "consumer_defensive": "XLP",
    "utilities": "XLU",
    "basic_materials": "XLB",
    "real_estate": "XLRE",
    "realestate": "XLRE",
    "communication_services": "XLC",
}

#: Category keyword → (symbol, rationale). Checked in order, so the more
#: specific phrases must precede the generic ones.
CATEGORY_RULES: list[tuple[str, str, str]] = [
    ("large growth", "IVW", "large-cap growth style benchmark"),
    ("large value", "IVE", "large-cap value style benchmark"),
    ("mid-cap growth", "IWF", "growth style benchmark"),
    ("mid-cap value", "IWD", "value style benchmark"),
    ("small growth", "IWO", "small-cap growth benchmark"),
    ("small value", "IWN", "small-cap value benchmark"),
    ("small blend", "IWM", "small-cap benchmark (Russell 2000)"),
    ("mid-cap", "MDY", "mid-cap benchmark (S&P MidCap 400)"),
    ("small", "IWM", "small-cap benchmark (Russell 2000)"),
    ("foreign", "EFA", "developed international benchmark (MSCI EAFE)"),
    ("international", "EFA", "developed international benchmark (MSCI EAFE)"),
    ("world", "ACWI", "global equity benchmark (MSCI ACWI)"),
    ("global", "ACWI", "global equity benchmark (MSCI ACWI)"),
    ("emerging", "EEM", "emerging-markets benchmark (MSCI EM)"),
    ("bond", "AGG", "US aggregate bond benchmark"),
    ("fixed income", "AGG", "US aggregate bond benchmark"),
    ("muni", "MUB", "municipal bond benchmark"),
    ("technology", "XLK", "technology sector benchmark"),
    ("health", "XLV", "healthcare sector benchmark"),
    ("financial", "XLF", "financials sector benchmark"),
    ("energy", "XLE", "energy sector benchmark"),
    ("utilities", "XLU", "utilities sector benchmark"),
    ("real estate", "XLRE", "real-estate sector benchmark"),
    ("natural resources", "XLB", "materials sector benchmark"),
    ("consumer", "XLY", "consumer sector benchmark"),
    ("industrials", "XLI", "industrials sector benchmark"),
    ("communication", "XLC", "communication-services sector benchmark"),
]

#: Equity categories where the broad US market is a sensible first reference.
_NON_US_EQUITY_HINTS = ("bond", "fixed income", "muni", "foreign", "international",
                        "emerging", "world", "global")


@dataclass
class Benchmark:
    """One selected benchmark and why it was chosen."""

    symbol: str
    rationale: str
    role: str  # "broad" | "category"


def dominant_sector(sector_weights: Mapping[str, float] | None) -> tuple[str, float] | None:
    """Heaviest sector and its weight, or None when weights are absent."""
    if not sector_weights:
        return None
    usable = {k: v for k, v in sector_weights.items() if isinstance(v, (int, float))}
    if not usable:
        return None
    key = max(usable, key=lambda k: usable[k])
    return key, float(usable[key])


def select_benchmarks(
    fund: str,
    meta: Mapping[str, Any] | None = None,
    override: Sequence[str] | None = None,
    max_benchmarks: int = 3,
    sector_concentration_threshold: float = 0.55,
) -> list[Benchmark]:
    """Choose 1-3 benchmarks for ``fund``, each with a printed rationale.

    Order of precedence:
      1. explicit ``override`` (config), used verbatim;
      2. a broad-market reference (skipped for bond/international mandates,
         where the US large-cap index is not a meaningful yardstick);
      3. a category-specific reference from the fund's Yahoo category;
      4. a sector reference when one sector dominates the portfolio.

    Self-benchmarking is detected and substituted (§3.3) so the report never
    presents beta≈1/R²≈1 against oneself as insight.
    """
    fund = fund.upper()
    if override:
        return [
            Benchmark(symbol.upper(), "specified in configuration", "override")
            for symbol in override
            if symbol
        ][:max_benchmarks]

    meta = dict(meta or {})
    category = str(meta.get("category") or "").lower()
    picks: list[Benchmark] = []

    broad_is_meaningful = not any(hint in category for hint in _NON_US_EQUITY_HINTS)
    if broad_is_meaningful:
        if fund == BROAD_DEFAULT:
            picks.append(
                Benchmark(
                    BROAD_ALTERNATE,
                    f"{fund} is itself the broad US large-cap benchmark, so a "
                    "small-cap index is used instead (comparing a fund to "
                    "itself yields beta 1.0 and R² 1.0, which says nothing)",
                    "broad",
                )
            )
        else:
            rationale = "broad US large-cap market reference (S&P 500)"
            if not category:
                # Say so rather than implying a category-aware choice was made.
                rationale += (
                    " — the fund's category was unavailable, so no "
                    "category-specific benchmark could be chosen"
                )
            picks.append(Benchmark(BROAD_DEFAULT, rationale, "broad"))

    for keyword, symbol, rationale in CATEGORY_RULES:
        if keyword in category:
            if symbol != fund and all(p.symbol != symbol for p in picks):
                picks.append(
                    Benchmark(symbol, f"{rationale} (fund category: {meta.get('category')})", "category")
                )
            break

    if len(picks) < max_benchmarks:
        dominant = dominant_sector(meta.get("sector_weights"))
        if dominant and dominant[1] >= sector_concentration_threshold:
            sector_key, weight = dominant
            symbol = SECTOR_ETFS.get(sector_key)
            if symbol and symbol != fund and all(p.symbol != symbol for p in picks):
                picks.append(
                    Benchmark(
                        symbol,
                        f"{weight:.0%} of the portfolio sits in "
                        f"{sector_key.replace('_', ' ')}, so its sector index is "
                        "a closer comparison than the broad market",
                        "category",
                    )
                )

    if not picks:  # nothing matched (unknown category, no weights)
        fallback = BROAD_ALTERNATE if fund == BROAD_DEFAULT else BROAD_DEFAULT
        picks.append(
            Benchmark(
                fallback,
                "default broad-market reference (fund category unavailable, so "
                "no category-specific benchmark could be chosen)",
                "broad",
            )
        )
    return picks[:max_benchmarks]


BENCHMARK_FIT_CAVEAT = (
    "Relative figures (alpha, beta, tracking error, active return) are only "
    "as meaningful as the benchmark fit. A low R² means the benchmark "
    "explains little of this fund's movement, and the relative statistics "
    "against it should be treated accordingly."
)
