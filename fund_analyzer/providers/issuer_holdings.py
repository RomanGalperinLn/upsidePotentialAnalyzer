"""Issuer full-holdings provider: complete daily holdings from fund sponsors.

ETF issuers publish complete holdings files on their product pages; this
provider downloads and parses them via a data-driven registry
(``data/issuer_registry.json`` — ticker → issuer/url/format). Anything that
goes wrong (unregistered ticker, download blocked, parse failure) returns
``None`` so the chain falls back to the Yahoo top-10 provider with a visible
note — issuer files are an upgrade, never a requirement.

Parser reality (validated live against SSGA on 2026-07-19; iShares/Invesco
built to their documented layouts):

* Files carry preamble rows (fund name, "as of" date) before the real header
  and legal-disclaimer footers after the data. Row positions shift, so the
  header is found by scanning for its expected column names, and parsing
  stops at the first malformed/empty row after data begins — never at a
  hardcoded row count.
* Weights are percent-scaled BY FORMAT CONTRACT and are divided by 100
  unconditionally. The v1 max()>1.5 heuristic is wrong here: an equal-weight
  fund's top holding can be 0.4%, which the heuristic would misread as a
  40% fraction.
* Full files contain cash, FX forwards, futures, collateral, and sometimes
  negative weights (payables/shorts). Asset class is taken from the file so
  no quote lookup is burned classifying them; negative weights are carried
  through with their sign.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import re
import ssl
import urllib.request
from typing import Any, Callable

from ..cache import HOLDINGS_TTL, CacheLike, NullCache
from ..core import Holding
from ..paths import bundled_data_path
from .base import HoldingsResult

log = logging.getLogger(__name__)

REGISTRY_RELATIVE_PATH = "fund_analyzer/data/issuer_registry.json"

#: Polite browser-like User-Agent — issuer CDNs reject the urllib default.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 FundAnalyzer/2.0"
)

FETCH_TIMEOUT = 30.0

#: Asset-class values (lowercased substrings) that mean "not an equity" —
#: these rows keep their weight in totals but never get a target lookup.
NON_EQUITY_ASSET_CLASSES = (
    "cash",
    "money market",
    "futures",
    "future",
    "fx",
    "forward",
    "derivative",
    "bond",
    "fixed income",
    "collateral",
    "repo",
)


def is_equity_asset_class(asset_class: str | None) -> bool:
    """True when the issuer file's asset class marks an equity (or is absent).

    Unknown/missing classes count as equity so the quote lookup can decide —
    only explicit non-equity classes skip the lookup.
    """
    if asset_class is None or not asset_class.strip():
        return True
    lowered = asset_class.lower()
    if "equity" in lowered:
        return True
    return not any(marker in lowered for marker in NON_EQUITY_ASSET_CLASSES)


# --- Registry ---------------------------------------------------------------


def load_registry(path: Any | None = None) -> dict[str, dict[str, str]]:
    """Load the ticker→source registry; missing/corrupt file → empty registry."""
    registry_path = path if path is not None else bundled_data_path(REGISTRY_RELATIVE_PATH)
    try:
        with open(registry_path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        log.warning("issuer registry unreadable at %s — issuer holdings disabled", registry_path)
        return {}
    return {
        key.upper(): value
        for key, value in raw.items()
        if not key.startswith("_") and isinstance(value, dict)
    }


# --- Shared parsing helpers -------------------------------------------------


_AS_OF_RE = re.compile(r"as of[:\s\"]*([A-Za-z0-9, /-]+)", re.IGNORECASE)


def _extract_as_of(text: str) -> str | None:
    """Pull the as-of date out of a preamble cell/line, lightly cleaned."""
    match = _AS_OF_RE.search(text)
    if not match:
        return None
    value = match.group(1).strip().strip('",').strip()
    return value or None


def _parse_weight_percent(raw: Any) -> float | None:
    """Parse a percent-scaled weight cell ('7.75', '"1,234.5"', -0.05) → fraction."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw) / 100.0
    text = str(raw).strip().strip('"').replace(",", "").replace("%", "")
    if not text or text in {"-", "--", "N/A"}:
        return None
    try:
        return float(text) / 100.0
    except ValueError:
        return None


def _clean_symbol(raw: Any) -> str:
    """Normalize a ticker cell: trim whitespace (Invesco pads with spaces)."""
    return str(raw).strip() if raw is not None else ""


def _find_header(
    rows: list[list[Any]], required: tuple[str, ...], scan_limit: int = 25
) -> tuple[int, dict[str, int]] | None:
    """Scan for the header row by matching expected column names.

    Returns ``(row_index, column_map)`` where ``column_map`` maps a
    lowercased column label to its index — tolerant of column reordering.
    Never assumes a fixed preamble length.
    """
    for i, row in enumerate(rows[:scan_limit]):
        labels = {str(c).strip().lower(): j for j, c in enumerate(row) if c is not None}
        if all(any(req in label for label in labels) for req in required):
            resolved: dict[str, int] = {}
            for label, j in labels.items():
                resolved.setdefault(label, j)
            return i, resolved
    return None


def _column(colmap: dict[str, int], *candidates: str) -> int | None:
    """Find a column index whose label contains any candidate substring."""
    for candidate in candidates:
        for label, index in colmap.items():
            if candidate in label:
                return index
    return None


def _cell(row: list[Any], index: int | None) -> Any:
    return row[index] if index is not None and index < len(row) else None


# --- Format parsers (pure; offline-testable) --------------------------------


def parse_ishares_csv(text: str) -> tuple[list[Holding], str | None]:
    """Parse an iShares holdings CSV (preamble, quoted footer, Asset Class).

    Layout: free-form preamble lines (one contains ``Fund Holdings as of``),
    then a header row starting with ``Ticker`` and including ``Weight (%)``
    and ``Asset Class``, then data rows, then blank/disclaimer footer rows.
    """
    rows = list(csv.reader(io.StringIO(text)))
    as_of = None
    for row in rows[:25]:
        joined = " ".join(str(c) for c in row if c)
        if "as of" in joined.lower():
            as_of = _extract_as_of(joined)
            if as_of:
                break

    header = _find_header(rows, required=("ticker", "weight"))
    if header is None:
        raise ValueError(
            "iShares CSV: no header row containing Ticker/Weight found "
            f"in the first 25 rows (got {len(rows)} rows total)"
        )
    header_idx, colmap = header
    idx_ticker = _column(colmap, "ticker")
    idx_weight = _column(colmap, "weight (%)", "weight")
    idx_name = _column(colmap, "name")
    idx_sector = _column(colmap, "sector")
    idx_class = _column(colmap, "asset class")

    holdings: list[Holding] = []
    for row in rows[header_idx + 1 :]:
        symbol = _clean_symbol(_cell(row, idx_ticker))
        weight = _parse_weight_percent(_cell(row, idx_weight))
        if weight is None or (not symbol and not str(_cell(row, idx_name) or "").strip()):
            break  # first malformed/empty row after data = footer begins
        name = str(_cell(row, idx_name)).strip() if _cell(row, idx_name) else None
        sector = str(_cell(row, idx_sector)).strip() if _cell(row, idx_sector) else None
        asset_class = str(_cell(row, idx_class)).strip() if _cell(row, idx_class) else None
        holdings.append(
            Holding(symbol=symbol, weight=weight, name=name, sector=sector, asset_class=asset_class)
        )
    if not holdings:
        raise ValueError("iShares CSV: header found but no data rows parsed")
    return holdings, as_of


def parse_ssga_xlsx(content: bytes) -> tuple[list[Holding], str | None]:
    """Parse an SSGA/SPDR daily-holdings XLSX (validated live 2026-07-19).

    Layout: preamble rows (``Fund Name:``, ``Ticker Symbol:``, ``Holdings:
    As of 16-Jul-2026``), blank row, header (``Name, Ticker, Identifier,
    SEDOL, Weight, Sector, …``), data, long disclaimer footer. No Asset
    Class column: cash-like rows are classified by ticker/name.
    """
    import openpyxl  # local import: only needed for this format

    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]

    as_of = None
    for row in rows[:25]:
        joined = " ".join(str(c) for c in row if c is not None)
        if "as of" in joined.lower():
            as_of = _extract_as_of(joined)
            if as_of:
                break

    header = _find_header(rows, required=("ticker", "weight"))
    if header is None:
        raise ValueError("SSGA XLSX: no header row containing Ticker/Weight found")
    header_idx, colmap = header
    idx_ticker = _column(colmap, "ticker")
    idx_weight = _column(colmap, "weight")
    idx_name = _column(colmap, "name")
    idx_sector = _column(colmap, "sector")

    holdings: list[Holding] = []
    for row in rows[header_idx + 1 :]:
        symbol = _clean_symbol(_cell(row, idx_ticker))
        weight = _parse_weight_percent(_cell(row, idx_weight))
        if weight is None or not symbol:
            break  # blank row / disclaimer footer reached
        name_cell = _cell(row, idx_name)
        name = str(name_cell).strip() if name_cell is not None else None
        sector_cell = _cell(row, idx_sector)
        sector = str(sector_cell).strip() if sector_cell not in (None, "-") else None
        asset_class = _ssga_asset_class(symbol, name)
        holdings.append(
            Holding(symbol=symbol, weight=weight, name=name, sector=sector, asset_class=asset_class)
        )
    if not holdings:
        raise ValueError("SSGA XLSX: header found but no data rows parsed")
    return holdings, as_of


def _ssga_asset_class(symbol: str, name: str | None) -> str | None:
    """SSGA files lack an Asset Class column — classify cash-like rows."""
    haystack = f"{symbol} {name or ''}".upper()
    if "CASH" in haystack or symbol in {"-", "--"}:
        return "Cash"
    if "FUT " in haystack or haystack.endswith("FUT") or "FUTURE" in haystack:
        return "Futures"
    return "Equity"


def parse_invesco_csv(text: str) -> tuple[list[Holding], str | None]:
    """Parse an Invesco holdings CSV.

    Layout: header on the first non-empty line (``Fund Ticker, Security
    Identifier, Holding Ticker, …, Weight, Name, …, Sector, Date``), data
    rows with space-padded tickers and a per-row Date column that carries
    the as-of date.
    """
    rows = list(csv.reader(io.StringIO(text)))
    header = _find_header(rows, required=("holding ticker", "weight"))
    if header is None:
        raise ValueError("Invesco CSV: no header row containing Holding Ticker/Weight found")
    header_idx, colmap = header
    idx_ticker = _column(colmap, "holding ticker")
    idx_weight = _column(colmap, "weight")
    idx_name = _column(colmap, "name")
    idx_sector = _column(colmap, "sector")
    idx_class = _column(colmap, "class of shares", "asset class")
    idx_date = _column(colmap, "date")

    holdings: list[Holding] = []
    as_of: str | None = None
    for row in rows[header_idx + 1 :]:
        symbol = _clean_symbol(_cell(row, idx_ticker))
        weight = _parse_weight_percent(_cell(row, idx_weight))
        name_cell = _cell(row, idx_name)
        name = str(name_cell).strip() if name_cell else None
        if weight is None or (not symbol and not name):
            break
        if as_of is None:
            date_cell = _cell(row, idx_date)
            if date_cell is not None and str(date_cell).strip():
                as_of = str(date_cell).strip()
        sector_cell = _cell(row, idx_sector)
        sector = str(sector_cell).strip() if sector_cell else None
        class_cell = _cell(row, idx_class)
        asset_class = _invesco_asset_class(symbol, name, str(class_cell).strip() if class_cell else None)
        holdings.append(
            Holding(symbol=symbol, weight=weight, name=name, sector=sector, asset_class=asset_class)
        )
    if not holdings:
        raise ValueError("Invesco CSV: header found but no data rows parsed")
    return holdings, as_of


def _invesco_asset_class(symbol: str, name: str | None, share_class: str | None) -> str | None:
    """Invesco's 'Class of Shares' is share-class info, not asset class —
    classify cash-like rows from symbol/name instead."""
    haystack = f"{symbol} {name or ''}".upper()
    if "CASH" in haystack or "MONEY MARKET" in haystack or "GOVT OBLIG" in haystack:
        return "Cash"
    return share_class or "Equity"


def parse_invesco_json(text: str) -> tuple[list[Holding], str | None]:
    """Parse Invesco's holdings API (``dng-api.invesco.com/.../holdings/fund``).

    Invesco retired the CSV download (validated 2026-11-02: the old URL now
    serves the website's HTML). The JSON carries ``effectiveBusinessDate`` and a
    ``holdings`` list with ``ticker``, ``issuerName``, percent-scaled
    ``percentageOfTotalNetAssets`` and ``securityTypeName``. Rows without a
    weight (zero-position currency lines) are skipped. No sector field — the
    engine falls back to the quote's sector.
    """
    data = json.loads(text)
    rows = data.get("holdings") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invesco JSON: no 'holdings' list")
    holdings: list[Holding] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        weight = _parse_weight_percent(row.get("percentageOfTotalNetAssets"))
        symbol = _clean_symbol(row.get("ticker"))
        name = (str(row.get("issuerName")).strip() or None) if row.get("issuerName") else None
        if weight is None or (not symbol and not name):
            continue
        holdings.append(
            Holding(
                symbol=symbol,
                weight=weight,
                name=name,
                sector=None,
                asset_class=_invesco_security_type(row.get("securityTypeName")),
            )
        )
    if not holdings:
        raise ValueError("Invesco JSON: holdings list parsed to zero rows")
    as_of = data.get("effectiveBusinessDate") or data.get("effectiveDate")
    return holdings, (str(as_of)[:10] if as_of else None)


def _invesco_security_type(security_type: Any) -> str:
    """Map Invesco's securityTypeName onto the asset classes the engine knows.

    "Currency" must become "Cash": it is not in NON_EQUITY_ASSET_CLASSES, so
    passing it through would send the cash line to a price-target lookup.
    """
    t = str(security_type or "").strip().lower()
    if "collateral" in t:
        return "Collateral"
    if "future" in t:
        return "Futures"
    if "currency" in t or "cash" in t or "money market" in t:
        return "Cash"
    return "Equity"


def parse_ark_csv(text: str) -> tuple[list[Holding], str | None]:
    """Parse an ARK daily-holdings CSV (validated live 2026-07-20).

    Layout: header on the first line (``date, fund, company, ticker, cusip,
    shares, market value ($), weight (%)``), data rows with percent-string
    weights (``10.40%``), a per-row ``date`` column carrying the as-of date,
    money-market/cash rows and foreign/warrant lines with an EMPTY ticker
    (kept — they are real positions), then a quoted disclaimer footer line.
    No sector column — valuation mode falls back to Yahoo's sector.
    """
    rows = list(csv.reader(io.StringIO(text)))
    header = _find_header(rows, required=("ticker", "weight"))
    if header is None:
        raise ValueError("ARK CSV: no header row containing ticker/weight found")
    header_idx, colmap = header
    idx_ticker = _column(colmap, "ticker")
    idx_weight = _column(colmap, "weight")
    idx_name = _column(colmap, "company", "name")
    idx_date = _column(colmap, "date")

    holdings: list[Holding] = []
    as_of: str | None = None
    for row in rows[header_idx + 1 :]:
        symbol = _clean_symbol(_cell(row, idx_ticker))
        weight = _parse_weight_percent(_cell(row, idx_weight))
        name_cell = _cell(row, idx_name)
        name = str(name_cell).strip() if name_cell else None
        if weight is None or (not symbol and not name):
            break  # disclaimer footer (single quoted cell) reached
        if as_of is None:
            date_cell = _cell(row, idx_date)
            if date_cell is not None and str(date_cell).strip():
                as_of = str(date_cell).strip()
        holdings.append(
            Holding(
                symbol=symbol,
                weight=weight,
                name=name,
                sector=None,
                asset_class=_ark_asset_class(name),
            )
        )
    if not holdings:
        raise ValueError("ARK CSV: header found but no data rows parsed")
    return holdings, as_of


def _ark_asset_class(name: str | None) -> str | None:
    """ARK files have no asset-class column — classify cash-like rows by name."""
    haystack = (name or "").upper()
    if any(m in haystack for m in ("TRSY", "TREASURY", "MONEY MARKET", "GOVT OBLIG", "CASH")):
        return "Cash"
    return "Equity"


PARSERS: dict[str, Callable[..., tuple[list[Holding], str | None]]] = {
    "ishares_csv": parse_ishares_csv,
    "ssga_xlsx": parse_ssga_xlsx,
    "invesco_csv": parse_invesco_csv,
    "invesco_json": parse_invesco_json,
    "ark_csv": parse_ark_csv,
}

#: Formats whose payload is binary (base64-encoded in the cache).
BINARY_FORMATS = {"ssga_xlsx"}


# --- Provider ---------------------------------------------------------------


class IssuerHoldingsProvider:
    """`HoldingsProvider` serving complete issuer files, registry-driven.

    Downloads with a polite User-Agent, one retry on failure, 24 h cache.
    Every failure path returns None so the chain falls back to Yahoo top-10.
    """

    name = "issuer"

    def __init__(
        self,
        cache: CacheLike | None = None,
        registry: dict[str, dict[str, str]] | None = None,
        fetcher: Callable[[str], bytes] | None = None,
    ) -> None:
        self._cache: CacheLike = cache if cache is not None else NullCache()
        self._registry = registry if registry is not None else load_registry()
        self._fetch_url = fetcher if fetcher is not None else self._download

    def covers(self, ticker: str) -> bool:
        """True when the registry has an entry — a later failure then earns a
        visible fallback note instead of a silent pass-through."""
        return ticker.upper() in self._registry

    def fetch(self, ticker: str) -> HoldingsResult | None:
        """Return full holdings for ``ticker``, or None to trigger fallback."""
        entry = self._registry.get(ticker.upper())
        if entry is None:
            log.debug("%s not in issuer registry", ticker)
            return None
        fmt = entry.get("format", "")
        parser = PARSERS.get(fmt)
        if parser is None:
            log.warning("issuer registry entry for %s has unknown format %r", ticker, fmt)
            return None

        content, from_cache = self._get_content(ticker, entry)
        if content is None:
            return None
        try:
            payload: Any = content if fmt in BINARY_FORMATS else content.decode("utf-8-sig", errors="replace")
            holdings, as_of = parser(payload)
        except Exception as exc:
            log.warning("issuer file for %s failed to parse (%s) — falling back", ticker, exc)
            log.debug("issuer parse traceback", exc_info=True)
            return None
        if not from_cache:
            # Cache only content that PARSED — a bot-wall or truncated
            # download must never be memoized as a holdings file.
            self._cache.set(
                self._cache_key(ticker),
                {"b64": base64.b64encode(content).decode("ascii")},
            )
        return HoldingsResult(
            holdings=holdings,
            source=f"issuer file ({entry.get('issuer', 'unknown')})",
            full=True,
            as_of=as_of,
        )

    # -- internals -----------------------------------------------------------

    @staticmethod
    def _cache_key(ticker: str) -> str:
        return f"issuerfile:{ticker.upper()}"

    def _get_content(self, ticker: str, entry: dict[str, str]) -> tuple[bytes | None, bool]:
        """Return ``(content, from_cache)``; caching happens after a
        successful parse in :meth:`fetch`, never here."""
        cached = self._cache.get(self._cache_key(ticker), HOLDINGS_TTL)
        if cached is not None:
            try:
                return base64.b64decode(cached["b64"]), True
            except (KeyError, TypeError, ValueError):
                pass  # unreadable cache entry — refetch

        url = entry["url"].format(ticker=ticker.upper(), ticker_lower=ticker.lower())
        content: bytes | None = None
        for attempt in (1, 2):  # one retry, then give up (chain falls back)
            try:
                content = self._fetch_url(url)
                break
            except Exception as exc:
                log.warning(
                    "issuer download failed for %s (attempt %d/2): %s",
                    ticker,
                    attempt,
                    exc,
                )
                log.debug("issuer download traceback", exc_info=True)
        if content is None:
            return None, False
        if _looks_like_html(content):
            log.warning("issuer endpoint for %s returned HTML (blocked?) — falling back", ticker)
            return None, False
        return content, False

    @staticmethod
    def _download(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        context = _ssl_context()
        with urllib.request.urlopen(
            request, timeout=FETCH_TIMEOUT, context=context
        ) as response:
            return response.read()


def _ssl_context() -> ssl.SSLContext:
    """SSL context backed by certifi's CA bundle when available.

    python.org macOS builds ship without system CA integration, so the
    default context fails verification on machines that never ran
    "Install Certificates.command". certifi is a yfinance transitive
    dependency, so it is effectively always present.
    """
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # pragma: no cover - certifi genuinely absent
        return ssl.create_default_context()


def _looks_like_html(content: bytes) -> bool:
    """Issuer endpoints sometimes answer bot-walls with HTML, status 200.

    Checked broadly: Invesco's wall opens with an HTML comment, not
    ``<!DOCTYPE``, so the first KB is searched for an ``<html`` tag too.
    """
    head = content[:1024].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b"<!--", b"<script")):
        return True
    return b"<html" in head
