"""Fund look-through — true underlying exposure (pure) — §8.

The MPT layer treats every CSV row (stock OR fund) as one asset with its own
return series; that is the correct level for the §1 math and is NEVER mixed with
look-through. THIS module is the *separate* exposure layer: it decomposes each
fund/ETF line into its underlying holdings and combines them with the direct
positions to answer "what do you actually own?".

Outputs (§8.2): combined weight per underlying name across direct + all funds,
true sector allocation, pairwise overlap between the funds held (reusing the v2
overlap math), and the line-item vs look-through effective-N — whose gap is the
diversification illusion and the headline of the panel.

Hidden layers: partial coverage propagates (a figure built on top-10 data says
so, and the uncovered fund weight lands in a disclosed "unmapped" bucket);
unresolvable underlying symbols aggregate into that bucket too. Pure: holdings
are supplied by the provider layer (fetched once, cached — no double-fetch).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .core import (
    OverlapResult,
    canonical_symbol,
    compute_overlap,
    concentration,
)


@dataclass
class ExposureSource:
    source: str          # "direct" or a fund ticker
    weight: float        # portfolio-level weight contributed via this source


@dataclass
class UnderlyingExposure:
    symbol: str
    total_weight: float
    sources: list[ExposureSource] = field(default_factory=list)
    sector: str | None = None

    def describe(self) -> str:
        """e.g. 'AAPL ≈ 7.2% total: 1.5% direct + 3.9% via QQQ + 1.8% via VOO'."""
        parts = " + ".join(
            f"{s.weight * 100:.1f}% {'direct' if s.source == 'direct' else 'via ' + s.source}"
            for s in sorted(self.sources, key=lambda s: -s.weight)
        )
        return f"{self.symbol} ≈ {self.total_weight * 100:.1f}% total: {parts}"


@dataclass
class LookThrough:
    exposures: list[UnderlyingExposure]              # sorted by total weight desc
    sector_allocation: dict[str, float]
    unmapped_weight: float
    pairwise_overlap: list[dict[str, Any]]           # {a, b, weighted_overlap, n_shared}
    line_item_effective_n: float | None
    look_through_effective_n: float | None
    coverage: dict[str, str]                          # fund → "full" | "top-10"
    warnings: list[str] = field(default_factory=list)

    def top(self, n: int = 20) -> list[UnderlyingExposure]:
        return self.exposures[:n]

    @property
    def diversification_gap(self) -> float | None:
        """look-through effective-N minus line-item effective-N (the illusion)."""
        if self.line_item_effective_n is None or self.look_through_effective_n is None:
            return None
        return self.look_through_effective_n - self.line_item_effective_n


def _fund_weight_map(holdings: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """{canonical symbol → weight} for one fund's holdings (positive only)."""
    out: dict[str, float] = {}
    for h in holdings:
        sym = canonical_symbol(str(h.get("symbol") or ""))
        w = h.get("weight") or 0.0
        if sym and w > 0:
            out[sym] = out.get(sym, 0.0) + float(w)
    return out


def look_through(
    position_weights: Mapping[str, float],
    holdings_by_fund: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    full_coverage: Mapping[str, bool] | None = None,
    sector_by_symbol: Mapping[str, str] | None = None,
) -> LookThrough:
    """Decompose funds into underlying exposure and combine with direct holdings.

    ``position_weights`` are the portfolio's line-item weights (funds + stocks).
    ``holdings_by_fund`` maps a fund ticker to its holdings (each with ``symbol``
    and ``weight`` as a fraction of the fund); a ticker absent here is treated as
    a direct holding. ``full_coverage`` flags whether each fund's holdings are a
    full file or a top-10 slice (drives the coverage disclosure and the uncovered
    → unmapped bucket).
    """
    full_coverage = full_coverage or {}
    sector_by_symbol = sector_by_symbol or {}
    exposures: dict[str, UnderlyingExposure] = {}
    unmapped = 0.0
    coverage: dict[str, str] = {}
    warnings: list[str] = []

    def add(symbol: str, source: str, weight: float) -> None:
        symbol = canonical_symbol(symbol)
        if not symbol or weight <= 0:
            return
        exp = exposures.get(symbol)
        if exp is None:
            exp = UnderlyingExposure(symbol=symbol, total_weight=0.0,
                                     sector=sector_by_symbol.get(symbol))
            exposures[symbol] = exp
        exp.total_weight += weight
        # merge into an existing same-source line or append
        for s in exp.sources:
            if s.source == source:
                s.weight += weight
                break
        else:
            exp.sources.append(ExposureSource(source, weight))

    fund_maps: dict[str, dict[str, float]] = {}
    for ticker, w_p in position_weights.items():
        if w_p <= 0:
            continue
        holdings = holdings_by_fund.get(ticker)
        if holdings:                                   # a fund: distribute weight
            wmap = _fund_weight_map(holdings)
            fund_maps[ticker] = wmap
            covered = sum(wmap.values())
            full = bool(full_coverage.get(ticker, True))
            coverage[ticker] = "full" if full else "top-10"
            for sym, hw in wmap.items():
                add(sym, ticker, w_p * hw)
            if covered < 1.0 - 1e-6:                   # uncovered tail → unmapped
                unmapped += w_p * (1.0 - covered)
                if not full:
                    warnings.append(
                        f"{ticker}: look-through uses top-10 holdings "
                        f"({covered * 100:.0f}% of the fund); the rest is in the unmapped bucket"
                    )
        else:                                          # a direct stock (or opaque fund)
            add(ticker, "direct", w_p)

    exposure_list = sorted(exposures.values(), key=lambda e: -e.total_weight)

    # true sector allocation (only over symbols with a known sector)
    sector_alloc: dict[str, float] = {}
    for e in exposure_list:
        if e.sector:
            sector_alloc[e.sector] = sector_alloc.get(e.sector, 0.0) + e.total_weight
    sec_total = sum(sector_alloc.values())
    if sec_total > 0:
        sector_alloc = {k: v / sec_total for k, v in sorted(sector_alloc.items(), key=lambda kv: -kv[1])}

    # pairwise overlap between the funds held (v2 overlap math)
    pairwise: list[dict[str, Any]] = []
    fund_tickers = sorted(fund_maps)
    for i in range(len(fund_tickers)):
        for j in range(i + 1, len(fund_tickers)):
            a, b = fund_tickers[i], fund_tickers[j]
            res: OverlapResult = compute_overlap(a, fund_maps[a], b, fund_maps[b])
            pairwise.append({"a": a, "b": b,
                             "weighted_overlap": res.weighted_overlap,
                             "n_shared": res.n_shared})

    # effective-N: line items vs look-through (the diversification illusion)
    _, line_item_n = concentration([w for w in position_weights.values() if w > 0])
    lt_weights = [e.total_weight for e in exposure_list]
    if unmapped > 0:
        lt_weights.append(unmapped)                    # honest: unmapped as one bucket
    _, look_through_n = concentration(lt_weights)

    return LookThrough(
        exposures=exposure_list, sector_allocation=sector_alloc, unmapped_weight=unmapped,
        pairwise_overlap=pairwise, line_item_effective_n=line_item_n,
        look_through_effective_n=look_through_n, coverage=coverage, warnings=warnings,
    )
