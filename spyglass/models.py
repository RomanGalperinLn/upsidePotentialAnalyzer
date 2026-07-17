"""SPYGLASS data models (§5). Every number carries provider + timestamp (§1.4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

Status = Literal["ok", "no_coverage", "not_equity", "resolution_failed",
                 "suspect", "data_conflict", "fetch_error"]

AssetClass = Literal["equity", "cash", "bond", "derivative", "other"]


@dataclass(frozen=True)
class Holding:
    raw_symbol: str | None      # exactly as the fund reported it
    symbol: str | None          # after resolve.normalize(); None if unresolvable
    name: str
    weight: float               # fraction of total fund assets (0.0421 = 4.21%)
    asset_class: AssetClass


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: float
    currency: str
    as_of: datetime             # fetch time (yfinance exposes no quote timestamp we trust)


@dataclass(frozen=True)
class PriceTarget:
    symbol: str
    mean: float
    median: float | None
    high: float | None
    low: float | None
    n_analysts: int | None
    currency: str | None        # None = provider did not state it (yfinance case;
                                # presumed listing currency — see DECISIONS.md)
    provider: str               # "yfinance" | "fmp" | "finnhub"
    as_of: datetime             # FETCH time for yfinance (no publication ts upstream)


@dataclass
class HoldingRow:
    holding: Holding
    quote: Quote | None
    target: PriceTarget | None
    upside_pct: float | None
    status: Status
    flags: list[str] = field(default_factory=list)


@dataclass
class FundReport:
    fund_symbol: str
    fund_name: str
    fund_type: str              # "ETF" | "MUTUALFUND" | "UNKNOWN"
    holdings_as_of: date | None # None => "unknown (Yahoo does not expose it)"
    top_n: int
    rows: list[HoldingRow]
    weighted_upside_covered: float | None
    mean_upside_covered: float | None
    covered_count: int
    total_count: int
    covered_weight: float
    top10_weight: float         # Σ weights of reported top-N (fraction of whole fund)
    warnings: list[str]
    generated_at: datetime
