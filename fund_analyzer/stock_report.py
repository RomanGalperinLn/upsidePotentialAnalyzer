"""Per-stock analysis report — pure composition (§0–§9).

The stock-level companion to the fund report. This module is deliberately
*pure*: it receives already-fetched data (an :class:`~fund_analyzer.core.UpsideQuote`,
score bundles, price series, FMP profile/peers/earnings) and returns a
serializable :class:`StockReportData`. All network access lives in the entry
points (CLI/GUI), never here, so the whole thing is offline-testable and
deterministic modulo the run timestamp.

Consistency is guaranteed *by construction* (§13.1): the analyst view is copied
verbatim from the same :class:`UpsideQuote` the fund table uses, beta is the
same :func:`analytics.regress` against the same benchmark/window, and the
composite/percentile come from the same :func:`core.score_holdings` — so the
report's target/upside/beta/composite equal the holding-detail payload and the
fund-table row for the same symbol.

Nothing here renders a rating or a verdict. The Global Evaluation is a
transparent restatement of the v3 sub-scores with their raw inputs; the headline
is a percentile among sector peers, never a star/letter/buy-sell label (§2).
"""

from __future__ import annotations

import base64
import statistics
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import pandas as pd

from . import analytics as an
from .core import MIN_SECTOR_PEERS, UpsideQuote, score_holdings
from .report.narrative import check_compliance

#: Fundamentals shown in the valuation/quality dimensions and key points. Each
#: is either a valuation multiple (lower = cheaper) or a quality metric; the
#: report only ever *describes* the value and its standing vs the peer median.
DISPLAY_METRICS = (
    "pe", "forward_pe", "peg", "roe", "gross_margin",
    "net_margin", "debt_equity", "revenue_growth",
)

# --- fixed, descriptive boilerplate (never advice) ---------------------------

#: Nominative-use disclosure for the company name/logo (§1). Names and logos are
#: trademarks of their owners, shown for identification only.
NOMINATIVE_NOTE = (
    "Company name and logo are shown for identification only (nominative use). "
    "Trademarks belong to their owners, who do not sponsor or endorse this report."
)

#: Standing caveats attached to every stock report (descriptive, not advice).
STOCK_CAVEATS = (
    "This report describes past and consensus data for one security; it is not "
    "advice, a recommendation, or a prediction, and it states no target of our own.",
    "Analyst targets are third-party consensus figures, not our estimates.",
    "Past performance and historical relationships do not indicate future results.",
)

#: Rounded-rectangle monogram palette (stable, colour-blind-safe-ish). Chosen by
#: a deterministic hash of the symbol so the same ticker always gets the same
#: colour without any randomness (scripts forbid Math.random-style entropy).
_MONOGRAM_PALETTE = (
    "#1f3a5f", "#37474f", "#4a3f6b", "#5d4037",
    "#2e5d4b", "#7b3f3f", "#3f5b7b", "#55506b",
)


# --- identity helpers (pure) --------------------------------------------------


def split_sentences(text: str) -> list[str]:
    """Naive but deterministic sentence split on '. ', '! ', '? '.

    Keeps the terminator with its sentence. Good enough for truncating a
    company blurb at a sentence boundary (§13.7) without a heavyweight parser.
    """
    out: list[str] = []
    buf = ""
    for i, ch in enumerate(text):
        buf += ch
        if ch in ".!?":
            nxt = text[i + 1] if i + 1 < len(text) else " "
            if nxt == " " or nxt == "":
                out.append(buf.strip())
                buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [s for s in out if s]


def truncate_description(
    text: str | None, *, max_sentences: int = 2, max_chars: int = 360
) -> str | None:
    """Trim a company description to a whole-sentence boundary (§13.7).

    Accumulates whole sentences until either limit would be exceeded; never cuts
    mid-sentence. Returns None for empty input.
    """
    if not text or not text.strip():
        return None
    sentences = split_sentences(text.strip())
    if not sentences:
        return None
    kept: list[str] = []
    total = 0
    for s in sentences:
        if len(kept) >= max_sentences:
            break
        if kept and total + 1 + len(s) > max_chars:
            break
        kept.append(s)
        total += (1 if total else 0) + len(s)
    if not kept:  # a single sentence longer than max_chars — keep it whole
        kept = [sentences[0]]
    return " ".join(kept)


def clean_quoted_description(
    text: str | None, *, max_sentences: int = 2, max_chars: int = 360
) -> str | None:
    """Truncated description, but only if banned-phrase-clean (§compliance).

    The provider blurb is third-party text; we quote it verbatim (attributed)
    only when it contains no advice/prediction wording, so the full-document
    banned-phrase test (§13.10) stays green. Otherwise the report falls back to
    the neutral generated identity line and omits the quote.
    """
    trimmed = truncate_description(text, max_sentences=max_sentences, max_chars=max_chars)
    if trimmed is None:
        return None
    if check_compliance(trimmed):
        return None
    return trimmed


def identity_line(
    name: str | None, symbol: str, *, industry: str | None,
    sector: str | None, exchange: str | None,
) -> str:
    """A neutral, generated one-liner that is always safe to render.

    Purely factual identification — no adjectives, no advice. Used as the
    headline description; the (optional) quoted blurb sits beneath it.

    When no company name is known (degraded mode), the subject *is* the ticker,
    so the parenthetical is dropped — the old form rendered "AAPL (AAPL)
    operates in…", which reads as a bug rather than as missing data.
    """
    subject = name or symbol
    if subject.upper() == symbol.upper():
        # Subject and ticker are the same string; naming it twice looks broken.
        head = symbol
        if industry and sector:
            body = f" operates in the {industry} industry within the {sector} sector."
        elif industry:
            body = f" operates in the {industry} industry."
        elif sector:
            body = f" operates in the {sector} sector."
        else:
            body = " — company profile unavailable."
        return head + body + (f" It is listed on {exchange}." if exchange else "")
    parts = [subject]
    if industry and sector:
        parts.append(f"operates in the {industry} industry within the {sector} sector")
    elif industry:
        parts.append(f"operates in the {industry} industry")
    elif sector:
        parts.append(f"operates in the {sector} sector")
    tail = f" It is listed on {exchange}." if exchange else ""
    if len(parts) == 1:
        return f"{subject} ({symbol})." + (tail if tail else "")
    return f"{parts[0]} ({symbol}) {parts[1]}." + tail


#: Corporate suffixes/stopwords dropped before taking monogram initials, so
#: "NVIDIA Corporation" → "NV" (not "NC") and "Apple Inc." → "AP".
_CORP_SUFFIXES = frozenset({
    "the", "inc", "corp", "corporation", "co", "company", "ltd", "limited",
    "plc", "llc", "lp", "holdings", "holding", "group", "sa", "ag", "nv",
    "se", "spa", "class",
})


def _initials(name: str | None, symbol: str) -> str:
    """One or two letters for the monogram: initials of the meaningful name
    words (corporate suffixes dropped), else the first two ticker letters."""
    if name:
        raw = name.replace("-", " ").replace(".", " ").replace(",", " ").split()
        words = [w for w in raw if w and w[0].isalnum() and w.lower() not in _CORP_SUFFIXES]
        if len(words) >= 2:
            return (words[0][0] + words[1][0]).upper()
        if len(words) == 1:
            return words[0][:2].upper()
    return (symbol[:2] or "?").upper()


def _monogram_svg(symbol: str, name: str | None) -> str:
    """A self-contained SVG monogram (letters on a solid rounded square)."""
    initials = _initials(name, symbol)
    colour = _MONOGRAM_PALETTE[sum(ord(c) for c in symbol.upper()) % len(_MONOGRAM_PALETTE)]
    font = "-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif"
    size = 44 if len(initials) < 2 else 38
    return (
        "<svg xmlns='http://www.w3.org/2000/svg' width='96' height='96' viewBox='0 0 96 96'>"
        f"<rect width='96' height='96' rx='14' fill='{colour}'/>"
        f"<text x='48' y='52' font-family='{font}' font-size='{size}' font-weight='600' "
        f"fill='#ffffff' text-anchor='middle' dominant-baseline='central'>{initials}</text>"
        "</svg>"
    )


def _image_mime(data: bytes) -> str | None:
    """Sniff a logo image's MIME type from its magic bytes (no PIL)."""
    if data[:8].startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    head = data[:256].lstrip()
    if head[:5].lower() == b"<?xml" or head[:4].lower() == b"<svg":
        return "image/svg+xml"
    return None


def resolve_logo(
    logo_bytes: bytes | None, symbol: str, name: str | None
) -> tuple[str, bool]:
    """Return ``(data_uri, is_monogram)`` — always a base64 ``data:`` URI (§13.7).

    A fetched logo is embedded as base64 (no external URL ever reaches the
    document). On 404/None/unknown-format we synthesize a monogram SVG and
    base64-encode *that* too — so even the SVG's ``xmlns`` never appears as raw
    ``http://`` text in the rendered document.
    """
    if logo_bytes:
        mime = _image_mime(logo_bytes)
        if mime:
            b64 = base64.b64encode(logo_bytes).decode("ascii")
            return f"data:{mime};base64,{b64}", False
    svg = _monogram_svg(symbol, name)
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}", True


# --- fund-table row parity (consistency) -------------------------------------


def quote_to_row(quote: UpsideQuote, *, name: str | None = None,
                 sector: str | None = None, weight: float | None = None) -> dict[str, Any]:
    """Build the canonical fund-table ext-row dict from a quote.

    Mirrors :func:`engine`'s ``rows_ext`` mapping exactly so the stock report's
    analyst view is field-for-field identical to the fund table and the
    holding-detail input for the same symbol (§13.1).
    """
    return {
        "symbol": quote.symbol,
        "name": name,
        "weight": weight,
        "sector": sector or quote.sector,
        "price": quote.price,
        "target": quote.target,
        "target_low": quote.target_low,
        "target_high": quote.target_high,
        "target_stat": quote.target_stat,
        "upside": quote.upside,
        "n_analysts": quote.n_analysts,
        "flags": list(quote.flags),
        "quote_type": quote.quote_type,
        "trailing_pe": quote.trailing_pe,
        "forward_pe": quote.forward_pe,
        "market_cap": quote.market_cap,
        "dispersion": quote.dispersion,
        "error": quote.error,
    }


def _returns(prices: pd.Series | None, window: str, frequency: str) -> pd.Series | None:
    if prices is None:
        return None
    return an.to_returns(an.window_slice(prices, window), frequency)


def day_move(prices: pd.Series | None) -> dict[str, Any]:
    """Last close, prior close and the move between them (§2.2 page-1 band).

    The quote carries a price but no previous close, so the day move is derived
    from the last two points of the (dividend-adjusted) price series. It is
    dated with the series' own last date rather than "today": on a weekend or a
    holiday the freshest close is not today's, and labeling it as today's would
    be a small lie in the most-read line of the report.

    Returns all-None when there are fewer than two closes — never 0.
    """
    empty = {"last_close": None, "previous_close": None, "day_change": None,
             "day_change_pct": None, "day_move_as_of": None}
    if prices is None:
        return empty
    series = an.to_series(prices).dropna()
    if len(series) < 2:
        return empty
    last = float(series.iloc[-1])
    prev = float(series.iloc[-2])
    return {
        "last_close": last,
        "previous_close": prev,
        "day_change": last - prev,
        "day_change_pct": (last / prev - 1.0) if prev else None,
        "day_move_as_of": str(series.index[-1])[:10],
    }


def _peer_medians(
    peer_funds: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, float], dict[str, int]]:
    """Median of each display metric across peers (self excluded).

    Mirrors the fund report's "no median of one" rule (§13.5): a median is
    published only with ≥ :data:`MIN_SECTOR_PEERS` peer observations; the count
    is always returned so the report can disclose how many peers backed it.
    """
    medians: dict[str, float] = {}
    counts: dict[str, int] = {}
    for metric in DISPLAY_METRICS:
        values = [float(f[metric]) for f in peer_funds
                  if f and isinstance(f.get(metric), (int, float))]
        counts[metric] = len(values)
        if len(values) >= MIN_SECTOR_PEERS:
            medians[metric] = float(statistics.median(values))
    return medians, counts


# --- the composed model -------------------------------------------------------


@dataclass
class StockReportData:
    """Everything the stock-report renderer needs for one security (§0–§9).

    Descriptive only. ``composite`` is the v3 weighted sub-score mean and
    ``percentile`` is the standing among the shown peer set — never a rating.
    """

    symbol: str
    as_of: str | None = None
    is_fund: bool = False          # ETF/fund ticker → caller redirects to fund report
    degraded: bool = False         # running without FMP (reduced report)
    degraded_reasons: list[str] = field(default_factory=list)

    # -- identity (§1) --------------------------------------------------------
    name: str | None = None
    exchange: str | None = None
    sector: str | None = None
    industry: str | None = None
    currency: str | None = None
    country: str | None = None
    market_cap: float | None = None
    website: str | None = None                 # data only; never rendered as a URL
    identity_line: str = ""
    description: str | None = None             # attributed quote, only if clean
    description_is_quoted: bool = False
    nominative_note: str = NOMINATIVE_NOTE
    logo_data_uri: str = ""
    logo_is_monogram: bool = True

    # -- last close & day move (§2.2 page-1 band; derived from the price series)
    last_close: float | None = None
    previous_close: float | None = None
    day_change: float | None = None            # last − previous, in currency
    day_change_pct: float | None = None        # last / previous − 1
    day_move_as_of: str | None = None          # the date `last_close` belongs to

    # -- analyst view (verbatim from the shared quote → consistency) ----------
    price: float | None = None
    target: float | None = None
    upside: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    target_stat: str | None = None
    n_analysts: int | None = None
    dispersion: float | None = None
    flags: list[str] = field(default_factory=list)
    trailing_pe: float | None = None
    forward_pe: float | None = None

    # -- peer cross-section (valuation/quality dimensions + key points) --------
    own_metrics: dict[str, float] = field(default_factory=dict)
    peer_medians: dict[str, float] = field(default_factory=dict)
    peer_metric_counts: dict[str, int] = field(default_factory=dict)

    # -- sensitivity (reused analytics) ---------------------------------------
    benchmark_symbol: str | None = None
    window: str = "1Y"
    frequency: str = "weekly"
    beta_to_benchmark: float | None = None
    r2_to_benchmark: float | None = None
    volatility_annual: float | None = None
    observations: int = 0

    # -- v3 evaluation (reused score_holdings) --------------------------------
    composite: float | None = None
    percentile: float | None = None            # among the shown peer set
    components: list[dict[str, Any]] = field(default_factory=list)
    weights_used: dict[str, float] = field(default_factory=dict)
    weights_configured: dict[str, float] = field(default_factory=dict)
    peer_symbols: list[str] = field(default_factory=list)
    peer_set_size: int = 0                     # self + covered peers scored

    # -- pass-through blocks for later phases ---------------------------------
    earnings: dict[str, Any] | None = None
    fundamentals: dict[str, Any] | None = None

    caveats: list[str] = field(default_factory=lambda: list(STOCK_CAVEATS))

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "symbol", "as_of", "is_fund", "degraded", "degraded_reasons",
            "name", "exchange", "sector", "industry", "currency", "country",
            "market_cap", "website", "identity_line", "description",
            "description_is_quoted", "nominative_note", "logo_data_uri",
            "logo_is_monogram",
            "last_close", "previous_close", "day_change", "day_change_pct",
            "day_move_as_of",
            "price", "target", "upside", "target_low", "target_high",
            "target_stat", "n_analysts", "dispersion", "flags",
            "trailing_pe", "forward_pe", "own_metrics", "peer_medians",
            "peer_metric_counts",
            "benchmark_symbol", "window", "frequency", "beta_to_benchmark",
            "r2_to_benchmark", "volatility_annual", "observations",
            "composite", "percentile", "components", "weights_used",
            "weights_configured", "peer_symbols", "peer_set_size",
            "earnings", "fundamentals", "caveats",
        )}


def compose_stock_report(
    *,
    symbol: str,
    quote: UpsideQuote,
    weights: Mapping[str, float],
    self_bundle: Mapping[str, Any] | None = None,
    peer_bundles: Sequence[Mapping[str, Any]] = (),
    enable_momentum: bool = True,
    profile: Mapping[str, Any] | None = None,
    logo_bytes: bytes | None = None,
    peer_symbols: Sequence[str] = (),
    earnings: Mapping[str, Any] | None = None,
    fundamentals: Mapping[str, Any] | None = None,
    symbol_prices: pd.Series | None = None,
    benchmark_prices: pd.Series | None = None,
    benchmark_symbol: str | None = None,
    window: str = "1Y",
    frequency: str = "weekly",
    as_of: str | None = None,
    has_fmp: bool = True,
) -> StockReportData:
    """Compose the per-stock report from injected data (pure; §0–§9, Phase 1 core).

    ``quote`` is the SAME :class:`UpsideQuote` the fund table evaluates, so the
    analyst view is verbatim. ``self_bundle``/``peer_bundles`` are
    :func:`score_holdings`-shaped dicts; scoring the target alongside its peers
    yields the composite (identical to the fund view for the same inputs) and
    the percentile among peers. Beta reuses :func:`analytics.regress`.
    """
    profile = dict(profile or {})
    symbol = symbol.upper()

    data = StockReportData(
        symbol=symbol, as_of=as_of, window=window, frequency=frequency,
        benchmark_symbol=(benchmark_symbol.upper() if benchmark_symbol else None),
        weights_configured={k: float(v) for k, v in weights.items()},
    )

    # -- fund/ETF redirect signal (§ entry-point) -----------------------------
    qtype = str(quote.quote_type or "").upper()
    data.is_fund = bool(profile.get("is_etf") or profile.get("is_fund")) or qtype in ("ETF", "MUTUALFUND")

    # -- identity (§1) --------------------------------------------------------
    data.name = profile.get("name") or symbol
    data.exchange = profile.get("exchange")
    data.sector = profile.get("sector") or quote.sector
    data.industry = profile.get("industry")
    data.currency = profile.get("currency") or quote.currency
    data.country = profile.get("country")
    data.market_cap = profile.get("market_cap") if profile.get("market_cap") is not None else quote.market_cap
    data.website = profile.get("website")
    data.identity_line = identity_line(
        data.name, symbol, industry=data.industry, sector=data.sector, exchange=data.exchange
    )
    quoted = clean_quoted_description(profile.get("description"))
    data.description = quoted
    data.description_is_quoted = quoted is not None
    data.logo_data_uri, data.logo_is_monogram = resolve_logo(logo_bytes, symbol, data.name)

    # -- analyst view — verbatim (consistency §13.1) --------------------------
    data.price = quote.price
    data.target = quote.target
    data.upside = quote.upside
    data.target_low = quote.target_low
    data.target_high = quote.target_high
    data.target_stat = quote.target_stat
    data.n_analysts = quote.n_analysts
    data.dispersion = quote.dispersion
    data.flags = list(quote.flags)
    data.trailing_pe = quote.trailing_pe
    data.forward_pe = quote.forward_pe

    # -- last close & day move (page-1 band) ----------------------------------
    for field_name, value in day_move(symbol_prices).items():
        setattr(data, field_name, value)

    # -- peer cross-section: own metrics + peer medians (§2 valuation/quality) -
    own_metrics = {k: float(v) for k, v in (fundamentals or {}).items()
                   if isinstance(v, (int, float)) and k in DISPLAY_METRICS}
    if quote.forward_pe is not None:
        own_metrics["forward_pe"] = float(quote.forward_pe)
    if quote.trailing_pe is not None:
        own_metrics.setdefault("pe", float(quote.trailing_pe))
    data.own_metrics = own_metrics
    peer_funds = [dict(b.get("fundamentals") or {}) for b in peer_bundles]
    medians, counts = _peer_medians(peer_funds)
    data.peer_medians = medians
    data.peer_metric_counts = counts

    # -- sensitivity: beta/vol vs the benchmark (reused analytics) ------------
    sym_ret = _returns(symbol_prices, window, frequency)
    bench_ret = _returns(benchmark_prices, window, frequency)
    if sym_ret is not None and bench_ret is not None:
        reg = an.regress(sym_ret, bench_ret, 0.0, frequency)
        data.beta_to_benchmark = reg.beta
        data.r2_to_benchmark = reg.r_squared
        data.observations = reg.observations
    if sym_ret is not None and len(sym_ret) >= 2:
        data.volatility_annual = an.annualized_volatility(sym_ret, frequency)

    # -- v3 evaluation: reuse score_holdings over [self] + peers --------------
    if self_bundle is None:
        self_bundle = {
            "symbol": symbol, "weight": None, "upside": quote.upside,
            "price": quote.price, "price_avg_200": None,
            "grades": None, "insider": None, "institutional": None,
            "fundamentals": dict(fundamentals) if fundamentals else None,
        }
    bundles = [dict(self_bundle, symbol=symbol)] + [dict(b) for b in peer_bundles]
    scores, _rollup = score_holdings(bundles, dict(weights), enable_momentum)
    me = scores.get(symbol)
    if me is not None:
        data.composite = me.composite
        data.percentile = me.percentile
        data.weights_used = dict(me.weights_used)
        data.weights_configured = dict(me.weights_configured)
        data.components = [
            {"key": c.key, "score": c.score, "available": c.available,
             "raw": dict(c.raw), "note": c.note}
            for c in me.components
        ]
    data.peer_symbols = [str(s).upper() for s in peer_symbols]
    data.peer_set_size = sum(1 for s in scores.values() if s.composite is not None)

    # -- pass-through blocks --------------------------------------------------
    data.earnings = dict(earnings) if earnings else None
    data.fundamentals = dict(fundamentals) if fundamentals else None

    # -- degradation notes (§13.9) --------------------------------------------
    # "Reduced" ≠ "empty": without FMP the report still carries a full Yahoo
    # identity, price, analyst targets and Yahoo fundamentals. What is genuinely
    # missing is the FMP-only material, and the note names exactly that so a
    # reader is not left wondering why sections are absent.
    if not has_fmp:
        data.degraded = True
        data.degraded_reasons.append(
            "Running without a company-data provider (FMP): the peer comparison, "
            "earnings history, dividends and insider/institutional ownership are "
            "unavailable. Company identity, price, analyst targets and Yahoo-sourced "
            "fundamentals are shown."
        )
    if not profile:
        data.degraded_reasons.append(
            "Company identity could not be resolved from any provider.")

    return data
