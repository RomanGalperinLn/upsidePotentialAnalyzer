"""Facade exposing the flat ``analyze_fund`` contract the GUI is built against.

The GUI (and any other presentation layer) depends only on this one function
and the plain dict it returns — never on the internal dataclasses, the
provider, or yfinance. Keeping the adapter here means the GUI file imports the
engine and nothing else.

Contract (stable):

    analyze_fund(fund_ticker, top_n=10, polite_delay=0.0, progress=None) -> dict

    {
      "fund": str,
      "rows": [(symbol, weight, price, target, upside), ...],  # fractions;
                                                               # price/target/
                                                               # upside may be None
      "blended_upside": float | None,   # rescaled over covered weight
      "coverage": float,                # covered weight as fraction of the fund
      "top_n_weight": float,            # top-N weight as fraction of the fund
    }

Raises :class:`ValueError` (human-readable message) on bad tickers / no
holdings / rate-limit blocks — every expected failure. Genuinely unexpected
exceptions propagate for the caller's broad handler.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from .cache import Cache
from .core import FundAnalyzerError, FundReport, analyze, normalize_ticker
from .providers.base import HoldingsProvider
from .providers.issuer_holdings import IssuerHoldingsProvider
from .providers.yahoo import YahooProvider, YahooTopHoldingsProvider

#: Default quote-fetch pool (Yahoo politeness; see core.MAX_POLITE_WORKERS).
DEFAULT_MAX_WORKERS = 4


def build_holdings_chain(
    provider: YahooProvider, cache: Cache | None = None
) -> list[HoldingsProvider]:
    """Default holdings chain: issuer full files first, Yahoo top-10 last."""
    return [
        IssuerHoldingsProvider(cache=cache if cache is not None else Cache()),
        YahooTopHoldingsProvider(provider),
    ]


def analyze_fund(
    fund_ticker: str,
    top_n: int = 10,
    polite_delay: float = 0.0,
    progress: Callable[[int, int, str], None] | None = None,
    depth: dict[str, Any] | None = None,
    max_workers: int = DEFAULT_MAX_WORKERS,
    holdings_chain: Sequence[HoldingsProvider] | None = None,
) -> dict[str, Any]:
    """Analyze one fund and return the flat presentation-layer dict.

    v1 keys (``fund``, ``rows`` 5-tuples, ``blended_upside``, ``coverage``,
    ``top_n_weight``) are preserved exactly; v2 information arrives as
    ADDITIVE keys only (``rows_ext``, provenance, depth, tail). ``progress``
    fires ``(i, n, symbol)`` as holdings complete — under the concurrent
    fetcher it may be invoked from worker threads (see
    :func:`fund_analyzer.core.fetch_quotes`). All expected failures surface
    as :class:`ValueError` with a user-safe message.
    """
    try:
        ticker = normalize_ticker(fund_ticker)
        cache = Cache()
        provider = YahooProvider(cache=cache)
        chain = (
            list(holdings_chain)
            if holdings_chain is not None
            else build_holdings_chain(provider, cache)
        )
        report = analyze(
            ticker,
            provider=provider,
            top=top_n,
            delay=polite_delay,
            progress=progress,
            holdings_chain=chain,
            depth=depth,
            max_workers=max_workers,
        )
    except FundAnalyzerError as exc:
        # NotAFundError / HoldingsUnavailableError / YahooBlockedError / …:
        # all already carry a human-readable message. Normalize the type to
        # the documented ValueError so callers have one thing to catch.
        raise ValueError(str(exc)) from exc

    return report_to_result(report)


def report_to_result(report: FundReport) -> dict[str, Any]:
    """Flatten a :class:`FundReport` into the stable result dict."""
    rows = [
        (
            r.holding.symbol,
            r.holding.weight,
            r.quote.price,
            r.quote.target,
            r.quote.upside,
        )
        for r in report.rows
    ]
    rows_ext = [
        {
            "symbol": r.holding.symbol,
            "name": r.holding.name,
            "weight": r.holding.weight,
            "sector": r.holding.sector or r.quote.sector,
            "asset_class": r.holding.asset_class,
            "price": r.quote.price,
            "target": r.quote.target,
            "target_low": r.quote.target_low,
            "target_high": r.quote.target_high,
            "upside": r.quote.upside,
            "n_analysts": r.quote.n_analysts,
            "flags": list(r.quote.flags),
            "quote_type": r.quote.quote_type,
            "in_blend": r.in_blend,
            "trailing_pe": r.quote.trailing_pe,
            "forward_pe": r.quote.forward_pe,
            "dispersion": r.quote.dispersion,
            "error": r.quote.error,
        }
        for r in report.rows
    ]
    return {
        # v1 contract — never rename or remove
        "fund": report.fund,
        "rows": rows,
        "blended_upside": report.blended_upside,
        "coverage": report.covered_weight,
        "top_n_weight": report.top_n_weight,
        # v2 additive keys
        "rows_ext": rows_ext,
        "holdings_as_of": report.holdings_as_of,
        "holdings_source": report.holdings_source,
        "holdings_full": report.holdings_full,
        "total_holdings_count": report.total_holdings_count,
        "total_weight": report.total_weight,
        "unanalyzed_tail": report.unanalyzed_tail,
        "depth_desc": report.depth_desc,
        "warnings": list(report.warnings),
        "blended_low": report.blended_low,
        "blended_high": report.blended_high,
        "target_stats_used": list(report.target_stats_used),
        "hhi": report.hhi,
        "effective_n": report.effective_n,
        "effective_n_basis": report.effective_n_basis,
    }
