"""Fund -> top holdings via yfinance funds_data (§6).

Shape verified against yfinance 1.2.0 (see DECISIONS.md): top_holdings is a
DataFrame indexed by `Symbol` with columns `Name`, `Holding Percent` (fractions).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from spyglass import resolve
from spyglass.models import Holding

log = logging.getLogger("spyglass.holdings")

FUND_TYPES = {"ETF", "MUTUALFUND"}


class NotAFundError(Exception):
    """Input symbol is a stock/other, not a fund."""


class FundLookupError(Exception):
    """Symbol could not be resolved to anything on Yahoo."""


@dataclass
class HoldingsResult:
    fund_symbol: str
    fund_name: str
    fund_type: str                  # "ETF" | "MUTUALFUND" | "UNKNOWN"
    holdings: list[Holding]
    warnings: list[str]
    stock_position: float | None    # fund-level equity fraction, if exposed


def fetch_holdings(symbol: str, top_n: int = 10, ticker_factory=None) -> HoldingsResult:
    """Fetch and normalize a fund's top holdings. Raises NotAFundError for
    equities, FundLookupError for unknown symbols; degrades gracefully otherwise."""
    import yfinance as yf
    factory = ticker_factory or yf.Ticker
    t = factory(symbol)
    warnings: list[str] = []

    try:
        info = t.info or {}
    except Exception as exc:                          # noqa: BLE001 — degrade, don't die
        log.warning("info fetch failed for %s: %s", symbol, exc)
        info = {}
    quote_type = info.get("quoteType")
    if quote_type == "EQUITY":
        raise NotAFundError(
            f"{symbol} is a stock, not a fund — SPYGLASS analyzes funds (ETFs/mutual funds)")
    # Existence: Yahoo returns a junk one-key dict ({'trailingPegRatio': None}) for bogus
    # tickers, so "non-empty info" proves nothing — require a type or a name (DECISIONS.md).
    exists = bool(quote_type or info.get("longName") or info.get("shortName"))
    if not exists:
        warnings.append(f"Yahoo returned no profile for {symbol}; attempted holdings anyway")
    elif quote_type not in FUND_TYPES:
        warnings.append(f"quoteType={quote_type!r} is not a recognized fund type; "
                        "attempted holdings anyway")

    fund_name = info.get("longName") or info.get("shortName") or symbol
    fund_type = quote_type if quote_type in FUND_TYPES else "UNKNOWN"

    df = None
    try:
        df = t.funds_data.top_holdings
    except Exception as exc:                          # noqa: BLE001
        log.warning("funds_data failed for %s: %s", symbol, exc)
    if df is None or len(df) == 0:
        if not exists:
            raise FundLookupError(f"{symbol}: not found on Yahoo Finance")
        return HoldingsResult(symbol.upper(), fund_name, fund_type, [],
                              warnings + [f"holdings unavailable from Yahoo Finance for {symbol}"],
                              None)

    holdings: list[Holding] = []
    for raw_sym, row in df.head(top_n).iterrows():
        raw = str(raw_sym) if raw_sym is not None else None
        name = str(row.get("Name", "") or "")
        try:
            weight = float(row.get("Holding Percent", 0.0) or 0.0)
        except (TypeError, ValueError):
            weight = 0.0
        if weight > 1.0:                              # defensive: percent-style input
            weight = weight / 100.0
            warnings.append(f"{raw}: weight looked like a percent; normalized to fraction")
        asset_class = resolve.classify_asset(raw, name)
        holdings.append(Holding(raw_symbol=raw, symbol=resolve.normalize(raw),
                                name=name, weight=weight, asset_class=asset_class))

    if len(holdings) < top_n:
        warnings.append(f"Yahoo returned only {len(holdings)} holdings (requested {top_n})")

    stock_pos = None
    try:
        ac = t.funds_data.asset_classes or {}
        stock_pos = float(ac.get("stockPosition")) if ac.get("stockPosition") is not None else None
    except Exception:                                  # noqa: BLE001 — optional signal only
        pass
    return HoldingsResult(symbol.upper(), fund_name, fund_type, holdings, warnings, stock_pos)
