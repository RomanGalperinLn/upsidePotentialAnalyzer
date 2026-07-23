"""Broker-proof portfolio-CSV ingestion (pure, no network) — §2.

Parses a user's holdings CSV in any of three formats, auto-detected by the
columns present:

* **A** ticker + shares                    → weights = sharesᵢ·priceᵢ / Σ (needs prices)
* **B** ticker + weight                    → weights normalized to 1 (disclosed)
* **C** ticker + shares + cost (+ date)    → A plus per-lot P&L and annualized return

and survives real broker exports: preamble rows and disclaimer footers (the
header is *found by scanning*, never a fixed row count — same technique as the
issuer-CSV parser), ``$`` signs, thousands commas, ``(parentheses)`` negatives,
``%`` suffixes, delimiter sniffing (comma/semicolon/tab), a UTF-8 BOM,
Excel-quoted fields, and blank lines. Every number goes through one hardened
cleaner. Rows that aren't assets — cash lines, unresolvable tickers, shorts —
are carried and flagged, never silently dropped and never crashing the parse.

Parsing is pure: formats A/C leave weights pending until :func:`resolve_weights`
is given current prices (fetched by the provider layer elsewhere).
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from dataclasses import dataclass, field
from typing import Any, Mapping

# --- header synonyms (case-insensitive), §2.1 -------------------------------

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ticker": ("ticker", "symbol", "sym", "security", "instrument"),
    "shares": ("shares", "quantity", "qty", "units", "share", "amount"),
    "weight": ("weight", "allocation", "%", "percent", "pct", "alloc", "target"),
    "cost": ("cost", "costbasis", "cost_basis", "cost basis", "price", "avgcost",
             "avg cost", "average cost", "purchase price", "purchaseprice", "basis"),
    "date": ("date", "purchase_date", "purchase date", "acquired", "acquisition date",
             "trade date", "date acquired"),
}

#: Symbols/lines that denote cash, mapped to the risk-free leg (Prop 5.7 / CML).
_CASH_TOKENS = frozenset({
    "cash", "usd", "$$", "$$$", "money market", "money-market", "mmkt", "spaxx",
    "fdrxx", "vmfxx", "swvxx", "fzfxx", "cash & cash investments", "cash and equivalents",
    "settlement fund", "sweep",
})


def _clean_number(raw: Any) -> float | None:
    """One hardened numeric parser: strips $, thousands commas, %, whitespace and
    quotes; reads ``(123)`` as −123. Returns None for blanks/garbage."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().strip('"').strip("'").strip()
    if not text or text.lower() in ("n/a", "na", "-", "--", "—"):
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]
    text = text.replace("$", "").replace(",", "").replace("%", "").replace(" ", "").strip()
    if text.startswith("-"):
        negative = True
        text = text[1:]
    try:
        value = float(text)
    except ValueError:
        return None
    return -value if negative else value


def _norm_ticker(raw: Any) -> str:
    """Uppercase/strip a ticker; drop a leading ``$``. Dot/dash retry happens at
    fetch time in the provider (§2.5), not here."""
    text = str(raw or "").strip().strip('"').strip("'").strip()
    if text.startswith("$") and len(text) > 1:
        text = text[1:]
    return text.upper()


def _looks_like_cash(ticker: str, name: str = "") -> bool:
    t = ticker.strip().lower()
    n = name.strip().lower()
    return t in _CASH_TOKENS or n in _CASH_TOKENS or t in ("$", "")


def _sniff_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        # fall back to whichever candidate appears most
        counts = {d: sample.count(d) for d in (",", ";", "\t")}
        return max(counts, key=counts.get) if any(counts.values()) else ","


def _rows(text: str) -> list[list[str]]:
    from .security import MAX_CSV_COLS, MAX_CSV_FIELD, MAX_CSV_ROWS, UnsafeInputError

    text = text.lstrip("﻿")                 # strip UTF-8 BOM
    delim = _sniff_delimiter(text[:4096])
    # Bound per-field memory (T3): the csv module otherwise allows 128 KB fields.
    try:
        csv.field_size_limit(MAX_CSV_FIELD)
    except (OverflowError, ValueError):  # pragma: no cover
        pass
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    out: list[list[str]] = []
    for row in reader:
        if len(row) > MAX_CSV_COLS:
            raise UnsafeInputError(
                f"CSV row has too many columns ({len(row)} > {MAX_CSV_COLS}).")
        if any(str(c).strip() for c in row):     # drop blank lines
            out.append(row)
            if len(out) > MAX_CSV_ROWS:
                raise UnsafeInputError(
                    f"CSV has too many rows (> {MAX_CSV_ROWS}). A holdings file "
                    "should be far smaller.")
    return out


def _match_header(row: list[str]) -> dict[str, int] | None:
    """If ``row`` contains a ticker column plus at least one of shares/weight/cost,
    return {canonical → column index}; else None."""
    colmap: dict[str, int] = {}
    for j, cell in enumerate(row):
        label = str(cell or "").strip().lower().strip('"')
        for canonical, names in _SYNONYMS.items():
            if canonical in colmap:
                continue
            if label in names or any(label == n for n in names):
                colmap[canonical] = j
    if "ticker" in colmap and ({"shares", "weight", "cost"} & set(colmap)):
        return colmap
    return None


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows):
        colmap = _match_header(row)
        if colmap is not None:
            return i, colmap
    return None


# --- parsed model -----------------------------------------------------------


@dataclass
class Lot:
    shares: float
    cost_basis: float | None = None
    purchase_date: str | None = None


@dataclass
class Position:
    ticker: str
    shares: float | None = None
    input_weight: float | None = None     # as given (format B), pre-normalization
    weight: float | None = None           # resolved fraction of the risky book
    cost_basis: float | None = None       # weighted-average across lots
    lots: list[Lot] = field(default_factory=list)
    is_cash: bool = False
    is_short: bool = False
    flags: list[str] = field(default_factory=list)
    # P&L (format C, filled by resolve_weights)
    price: float | None = None
    market_value: float | None = None
    cost_value: float | None = None
    pnl_abs: float | None = None
    pnl_pct: float | None = None
    annualized_since_purchase: float | None = None


@dataclass
class ParsedPortfolio:
    format: str                            # "A" | "B" | "C"
    positions: list[Position]
    cash_weight: float = 0.0
    weight_sum_raw: float | None = None    # format B: raw input weight sum
    total_value: float | None = None
    total_cost: float | None = None
    total_pnl_abs: float | None = None
    total_pnl_pct: float | None = None
    disclosures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    mixed_currency: bool = False

    def risky_positions(self, allow_shorts: bool = False) -> list[Position]:
        """Positions that enter the risky covariance: resolved, non-cash, and
        (unless shorts are enabled) non-short."""
        out = []
        for p in self.positions:
            if p.is_cash or "unresolved" in p.flags or "dropped" in p.flags:
                continue
            if p.is_short and not allow_shorts:
                continue
            out.append(p)
        return out


# --- parsing ---------------------------------------------------------------


def detect_format(colmap: Mapping[str, int]) -> str:
    """C when shares+cost present, A when shares only, B when weight only."""
    has_shares = "shares" in colmap
    has_cost = "cost" in colmap
    has_weight = "weight" in colmap
    if has_shares and has_cost:
        return "C"
    if has_shares:
        return "A"
    if has_weight:
        return "B"
    return "A"


def _parse_date(raw: Any) -> str | None:
    text = str(raw or "").strip().strip('"')
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%Y/%m/%d",
                "%m-%d-%Y", "%d-%b-%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_portfolio_csv(text: str) -> ParsedPortfolio:
    """Parse a holdings CSV into the raw model (pure; no prices needed yet).

    Aggregates multiple lots of the same ticker (summing shares, weighted-average
    cost, keeping lot detail); flags cash and short rows; carries everything.
    """
    from .security import check_csv_size

    check_csv_size(text)                     # T3: reject over-size payloads first
    rows = _rows(text)
    if not rows:
        return ParsedPortfolio("A", [], warnings=["empty file"])
    found = _find_header(rows)
    if found is None:
        return ParsedPortfolio("A", [], warnings=[
            "no header row containing a ticker column plus shares/weight/cost was found"
        ])
    header_idx, colmap = found
    fmt = detect_format(colmap)
    name_idx = None
    for j, cell in enumerate(rows[header_idx]):
        if str(cell or "").strip().lower() in ("name", "description", "security name"):
            name_idx = j

    def cell(row: list[str], key: str) -> Any:
        idx = colmap.get(key)
        return row[idx] if (idx is not None and idx < len(row)) else None

    by_ticker: dict[str, Position] = {}
    order: list[str] = []
    warnings: list[str] = []
    for row in rows[header_idx + 1:]:
        raw_ticker = cell(row, "ticker")
        ticker = _norm_ticker(raw_ticker)
        name = str(row[name_idx]).strip() if (name_idx is not None and name_idx < len(row)) else ""
        if not ticker and not name:
            continue
        is_cash = _looks_like_cash(ticker, name)
        shares = _clean_number(cell(row, "shares"))
        weight = _clean_number(cell(row, "weight"))
        cost = _clean_number(cell(row, "cost"))
        date = _parse_date(cell(row, "date"))
        if not ticker:
            continue
        key = ticker
        pos = by_ticker.get(key)
        if pos is None:
            pos = Position(ticker=ticker, is_cash=is_cash)
            by_ticker[key] = pos
            order.append(key)
        # aggregate
        if shares is not None:
            pos.shares = (pos.shares or 0.0) + shares
            pos.lots.append(Lot(shares=shares, cost_basis=cost, purchase_date=date))
        if weight is not None:
            pos.input_weight = (pos.input_weight or 0.0) + weight

    positions: list[Position] = []
    for key in order:
        pos = by_ticker[key]
        # weighted-average cost across lots with a cost basis
        priced_lots = [lot for lot in pos.lots if lot.cost_basis is not None and lot.shares]
        tot_sh = sum(abs(lot.shares) for lot in priced_lots)
        if tot_sh > 0:
            pos.cost_basis = sum(abs(lot.shares) * lot.cost_basis for lot in priced_lots) / tot_sh
        pos.is_short = (pos.shares is not None and pos.shares < 0)
        if pos.is_cash:
            pos.flags.append("cash")
        if pos.is_short:
            pos.flags.append("short")
        positions.append(pos)

    parsed = ParsedPortfolio(format=fmt, positions=positions, warnings=warnings)
    return parsed


# --- price resolution (given a price map) ----------------------------------


def resolve_weights(
    parsed: ParsedPortfolio,
    price_map: Mapping[str, float] | None = None,
    *,
    as_of: str | None = None,
    allow_shorts: bool = False,
    normalize_tolerance: float = 0.005,
) -> ParsedPortfolio:
    """Fill weights (and, for format C, P&L) given current prices.

    * **B** — normalize input weights to sum to 1; disclose if the raw sum was
      not ≈100% (percents) or ≈1 (fractions).
    * **A/C** — market value = shares·price; weight = value/Σ; cash carried as a
      cash weight excluded from the risky book; unresolvable tickers listed and
      dropped with the dropped weight disclosed.
    * **C** — per-position unrealized P&L ($ and %), portfolio totals, and simple
      annualized return since purchase per lot (needs ``as_of`` + parsed dates).
    """
    price_map = {str(k).upper(): float(v) for k, v in (price_map or {}).items()}
    as_of_date = _parse_date(as_of) if as_of else None
    disclosures: list[str] = list(parsed.disclosures)
    dropped: list[str] = []

    if parsed.format == "B":
        _resolve_weights_format_b(parsed, disclosures, allow_shorts, normalize_tolerance)
        parsed.disclosures = disclosures
        return parsed

    # formats A and C: value-weighted. Price every non-cash position first.
    included_value = 0.0        # denominator: risky longs (+ shorts if enabled) + cash
    for pos in parsed.positions:
        if pos.is_cash:
            continue
        price = price_map.get(pos.ticker)
        if price is None or pos.shares is None:
            pos.flags.append("unresolved")
            dropped.append(pos.ticker)
            continue
        pos.price = price
        pos.market_value = pos.shares * price          # signed (negative for shorts)
        if pos.is_short and not allow_shorts:
            continue                                    # carried & flagged, not weighted
        included_value += pos.market_value

    # cash value — a cash line's "shares" is a dollar amount; price defaults to 1
    cash_value = 0.0
    for pos in parsed.positions:
        if pos.is_cash:
            price = price_map.get(pos.ticker, 1.0)
            pos.price = price
            pos.market_value = (pos.shares or 0.0) * price
            cash_value += pos.market_value or 0.0

    grand_total = included_value + cash_value
    for pos in parsed.positions:
        if pos.is_cash or "unresolved" in pos.flags:
            continue
        if pos.is_short and not allow_shorts:
            continue
        if grand_total != 0 and pos.market_value is not None:
            pos.weight = pos.market_value / grand_total
    if grand_total != 0:
        parsed.cash_weight = cash_value / grand_total

    # P&L (format C) — computed for every priced position with a cost basis,
    # shorts included (a short profits when price falls).
    if parsed.format == "C":
        total_cost = 0.0
        total_pnl = 0.0
        for pos in parsed.positions:
            if pos.is_cash or pos.market_value is None or pos.cost_basis is None or not pos.shares:
                continue
            pos.cost_value = abs(pos.shares) * pos.cost_basis
            if pos.shares > 0:                          # long: value − cost
                pos.pnl_abs = pos.market_value - pos.cost_value
            else:                                       # short: cost − |value|
                pos.pnl_abs = pos.cost_value + pos.market_value
            pos.pnl_pct = (pos.pnl_abs / pos.cost_value) if pos.cost_value else None
            pos.annualized_since_purchase = _annualized_since_purchase(pos, as_of_date)
            total_cost += pos.cost_value
            total_pnl += pos.pnl_abs
        parsed.total_cost = total_cost
        parsed.total_pnl_abs = total_pnl
        parsed.total_pnl_pct = (total_pnl / total_cost) if total_cost else None

    parsed.total_value = grand_total
    if dropped:
        disclosures.append(
            f"could not resolve prices for {', '.join(sorted(set(dropped)))}; "
            f"dropped from the analysis ({len(set(dropped))} position(s))"
        )
    parsed.dropped = sorted(set(dropped))
    _short_disclosure(parsed, disclosures, allow_shorts)
    parsed.disclosures = disclosures
    return parsed


def _resolve_weights_format_b(parsed, disclosures, allow_shorts, tol):
    weights = [(p, p.input_weight) for p in parsed.positions
               if not p.is_cash and p.input_weight is not None]
    raw_sum = sum(w for _p, w in weights)
    parsed.weight_sum_raw = raw_sum
    looks_percent = raw_sum > 1.5 or max((w for _p, w in weights), default=0) > 1.5
    scale = 100.0 if looks_percent else 1.0
    if abs(raw_sum - scale) > tol * scale:
        disclosures.append(
            f"input weights summed to {raw_sum:.4g}"
            + ("%" if looks_percent else "")
            + f" (expected {'100%' if looks_percent else '1.0'}); normalized to 100%"
        )
    total = raw_sum if raw_sum != 0 else 1.0
    cash = next((p for p in parsed.positions if p.is_cash and p.input_weight), None)
    if cash:
        parsed.cash_weight = cash.input_weight / total
    for p, w in weights:
        p.weight = w / total
    _short_disclosure(parsed, disclosures, allow_shorts)


def _short_disclosure(parsed, disclosures, allow_shorts):
    shorts = [p.ticker for p in parsed.positions if p.is_short]
    if shorts and not allow_shorts:
        disclosures.append(
            f"short position(s) {', '.join(shorts)} excluded from the risky portfolio "
            "(enable short sales to include them)"
        )


def _annualized_since_purchase(pos: Position, as_of_date: str | None) -> float | None:
    """Simple (non-compounded) annualized return of the position since its
    earliest lot: total_return × (365.25 / days_held)."""
    if as_of_date is None or pos.cost_basis is None or pos.price is None or pos.cost_basis <= 0:
        return None
    dates = [lot.purchase_date for lot in pos.lots if lot.purchase_date]
    if not dates:
        return None
    earliest = min(dates)
    try:
        d0 = dt.date.fromisoformat(earliest)
        d1 = dt.date.fromisoformat(as_of_date)
    except ValueError:
        return None
    days = (d1 - d0).days
    if days <= 0:
        return None
    total_return = pos.price / pos.cost_basis - 1.0
    return total_return * (365.25 / days)
