"""Provider protocol — the contract every data source must implement.

To swap in a paid API later, write one new module in this package that
satisfies :class:`Provider` and construct it in ``__main__.py`` instead of
:class:`~fund_analyzer.providers.yahoo.YahooProvider`. Nothing in ``core.py``
or ``report.py`` changes.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..core import Holding, UpsideQuote


@runtime_checkable
class Provider(Protocol):
    """Data source for fund holdings and per-symbol quote/target data."""

    def get_fund_type(self, ticker: str) -> str | None:
        """Return the fund's quote type (e.g. ``"ETF"``, ``"MUTUALFUND"``,
        ``"EQUITY"``), or None when it cannot be determined."""
        ...  # pragma: no cover

    def get_holdings(self, ticker: str) -> list[Holding]:
        """Return the fund's top holdings with weights as fractions.

        Raises :class:`~fund_analyzer.core.HoldingsUnavailableError` when the
        provider has no holdings for the ticker.
        """
        ...  # pragma: no cover

    def get_quote(self, symbol: str) -> UpsideQuote:
        """Return price/target data for one holding.

        Must fill the raw fields only (price, target, low/high, analyst
        count, quote type, currency); ``upside``/``flags`` are computed by
        the core model. Should raise only for provider-level failures (e.g.
        rate limiting) — a symbol that simply has no data returns an empty
        :class:`~fund_analyzer.core.UpsideQuote`.
        """
        ...  # pragma: no cover

    def get_holdings_as_of(self, ticker: str) -> str | None:
        """Return the holdings' as-of date if the source exposes one, else
        None (the report then prints a fixed staleness note)."""
        ...  # pragma: no cover
