"""Provider protocol — the contract every data source must implement.

To swap in a paid API later, write one new module in this package that
satisfies :class:`Provider` and construct it in ``__main__.py`` instead of
:class:`~fund_analyzer.providers.yahoo.YahooProvider`. Nothing in ``core.py``
or ``report.py`` changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..core import Holding, UpsideQuote


@dataclass
class HoldingsResult:
    """Complete output of one holdings source, before any depth cut.

    ``holdings`` is every parsed row (full file for issuer sources, top-10
    for Yahoo) with weights as fractions of the fund. ``total_weight`` sums
    all row weights (including rows beyond the analyzed depth and negative
    rows), so the unanalyzed tail can be reported honestly.
    """

    holdings: list[Holding]
    source: str  # human-readable, e.g. "issuer file (ssga)" / "Yahoo top-10"
    full: bool  # True when this is a complete holdings file
    as_of: str | None  # parsed as-of date, if the source discloses one

    @property
    def total_weight(self) -> float:
        """Sum of every row weight (fraction of fund; negatives included)."""
        return sum(h.weight for h in self.holdings)


@runtime_checkable
class HoldingsProvider(Protocol):
    """One source in the holdings chain (issuer files, Yahoo top-10, …).

    ``fetch`` returns None when this source cannot serve the ticker (not in
    its registry, download failed, parse failed) — the chain then falls
    through to the next source and the report notes the fallback.
    """

    name: str

    def fetch(self, ticker: str) -> HoldingsResult | None:
        """Return the fund's holdings, or None to pass to the next source."""
        ...  # pragma: no cover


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

    def get_expected_move(self, symbol: str) -> tuple[float, str] | None:
        """Options-implied expected move ``(±fraction, expiry_date)`` for
        Mode C, or None when unoptionable/unavailable. Minimal providers may
        omit this method — core degrades every row to n/a."""
        ...  # pragma: no cover

    def get_multiples(self, symbol: str) -> dict | None:
        """SEAM for valuation mode v2: true historical multiple percentiles
        from a paid fundamentals API (e.g. FMP). Yahoo returns None — the
        cross-sectional PEs already ride on :meth:`get_quote`."""
        ...  # pragma: no cover
