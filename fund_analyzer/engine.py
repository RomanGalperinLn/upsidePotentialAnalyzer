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

from typing import Any, Callable

from .cache import Cache
from .core import FundAnalyzerError, analyze, normalize_ticker
from .providers.yahoo import YahooProvider


def analyze_fund(
    fund_ticker: str,
    top_n: int = 10,
    polite_delay: float = 0.0,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Analyze one fund and return the flat presentation-layer dict.

    ``progress`` is forwarded to the engine and called ``(i, n, symbol)``
    before each holding fetch (1-indexed). All expected failures surface as
    :class:`ValueError` with a message safe to show a user verbatim.
    """
    try:
        ticker = normalize_ticker(fund_ticker)
        report = analyze(
            ticker,
            provider=YahooProvider(cache=Cache()),
            top=top_n,
            delay=polite_delay,
            progress=progress,
        )
    except FundAnalyzerError as exc:
        # NotAFundError / HoldingsUnavailableError / YahooBlockedError / …:
        # all already carry a human-readable message. Normalize the type to
        # the documented ValueError so callers have one thing to catch.
        raise ValueError(str(exc)) from exc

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
    return {
        "fund": report.fund,
        "rows": rows,
        "blended_upside": report.blended_upside,
        "coverage": report.covered_weight,
        "top_n_weight": report.top_n_weight,
    }
