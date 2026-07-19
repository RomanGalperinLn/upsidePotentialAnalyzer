"""fund_analyzer — blended analyst-target upside for a fund's top holdings.

Given an ETF or mutual-fund ticker, fetches the fund's top holdings and, for
each equity holding, the current price and analyst consensus price target,
then reports a weight-blended upside figure with explicit coverage
disclosure.

Architecture (see README):
    providers/   data-source adapters (yahoo.py is the only yfinance import)
    core.py      pure aggregation & sanity logic — no I/O
    report.py    table rendering, JSON/CSV export
    cache.py     on-disk JSON cache with TTLs
    __main__.py  CLI entry point
"""

__version__ = "1.0.0"

from .engine import analyze_fund  # noqa: E402  (re-export for the GUI/CLI)

__all__ = ["analyze_fund", "__version__"]
