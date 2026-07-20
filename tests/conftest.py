"""Shared offline test doubles. No test in this suite touches the network."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

import pytest

from fund_analyzer.core import Holding, HoldingsUnavailableError, UpsideQuote


@pytest.fixture(autouse=True)
def _block_real_yfinance(monkeypatch):
    """Fail loudly if a test constructs a real ``yfinance.Ticker``.

    The suite must be fully offline. Tests that exercise Yahoo code paths
    patch ``yf.Ticker`` (or inject a ticker factory) themselves, which
    overrides this guard for their duration. Without it, a code path that
    silently falls back to live Yahoo — as the key-free signals provider
    does — turns into a slow, flaky, network-dependent test run.
    """
    import yfinance

    def _blocked(*args, **kwargs):  # pragma: no cover - only on misuse
        raise AssertionError(
            "Test attempted a real yfinance network call. Patch yf.Ticker or "
            "inject a fake client/ticker_factory instead."
        )

    monkeypatch.setattr(yfinance, "Ticker", _blocked)


def equity_quote(
    symbol: str,
    price: float,
    target: float,
    n_analysts: int = 20,
    target_low: float | None = None,
    target_high: float | None = None,
    target_stat: str = "median",
) -> UpsideQuote:
    """A well-formed EQUITY quote for tests."""
    return UpsideQuote(
        symbol=symbol,
        price=price,
        target=target,
        n_analysts=n_analysts,
        quote_type="EQUITY",
        target_stat=target_stat,
        target_low=target_low,
        target_high=target_high,
        currency="USD",
        resolved_symbol=symbol,
    )


@dataclass
class FakeProvider:
    """In-memory Provider — zero network, deterministic."""

    fund_type: str | None = "ETF"
    holdings: list[Holding] = field(default_factory=list)
    quotes: dict[str, UpsideQuote] = field(default_factory=dict)
    raise_for: set[str] = field(default_factory=set)
    as_of: str | None = None
    quote_calls: list[str] = field(default_factory=list)

    def get_fund_type(self, ticker: str) -> str | None:
        return self.fund_type

    def get_holdings(self, ticker: str) -> list[Holding]:
        if not self.holdings:
            raise HoldingsUnavailableError(f"No holdings data for '{ticker}'.")
        return list(self.holdings)

    def get_quote(self, symbol: str) -> UpsideQuote:
        self.quote_calls.append(symbol)
        if symbol in self.raise_for:
            raise RuntimeError(f"simulated fetch failure for {symbol}")
        if symbol in self.quotes:
            # Deep copy: core's model mutates the quote it receives.
            return copy.deepcopy(self.quotes[symbol])
        return UpsideQuote(symbol=symbol)  # resolves to nothing, like cash rows

    def get_holdings_as_of(self, ticker: str) -> str | None:
        return self.as_of
