"""DataService: the cache-aware pipeline core shared by main/doctor/compare.

Responsibilities: cache lookups (TTLs from config), polite jittered sleeps ONLY
on real network fetches, one shared yfinance Ticker per symbol per run (quote +
target reuse the same object, halving Yahoo round-trips), network-call counting,
and user alias application (opt-in, flagged).
"""
from __future__ import annotations

import dataclasses
import logging
import random
import time

from spyglass import config
from spyglass.cache import (Cache, holding_from_dict, quote_from_dict, target_from_dict,
                            to_jsonable)
from spyglass.compute import aggregate, build_row
from spyglass.fetch.holdings import HoldingsResult, fetch_holdings
from spyglass.fetch.quotes import fetch_quote
from spyglass.fetch.targets.base import get_target
from spyglass.models import FundReport, PriceTarget, Quote

log = logging.getLogger("spyglass.service")


class _TickerMemo:
    """One yfinance Ticker per symbol per run — its internal info cache means the
    quote fallback and the analyst-count lookup share a single HTTP fetch."""

    def __init__(self) -> None:
        self._cache: dict[str, object] = {}

    def __call__(self, symbol: str):
        import yfinance as yf
        if symbol not in self._cache:
            self._cache[symbol] = yf.Ticker(symbol)
        return self._cache[symbol]


class DataService:
    def __init__(self, cache: Cache, providers: list, aliases: dict[str, str] | None = None,
                 sleep=time.sleep) -> None:
        self.cache = cache
        self.providers = providers
        self.aliases = aliases or {}
        self.network_calls = 0
        self._sleep = sleep
        self._memo = _TickerMemo()

    # ---------------- politeness ----------------

    def _polite(self) -> None:
        self.network_calls += 1
        self._sleep(random.uniform(config.SLEEP_MIN_S, config.SLEEP_MAX_S))

    # ---------------- cached fetchers ----------------

    def holdings(self, fund: str, top_n: int) -> HoldingsResult:
        key = f"holdings:{fund}:{top_n}"
        hit, value = self.cache.get(key, config.TTL_HOLDINGS_S)
        if hit:
            # Re-resolve from raw_symbol on every cache READ: resolution is code, not
            # data — resolver fixes must apply immediately, not after the 24h TTL.
            from spyglass import resolve
            holdings = []
            for h in value["holdings"]:
                obj = holding_from_dict(h)
                holdings.append(dataclasses.replace(
                    obj, symbol=resolve.normalize(obj.raw_symbol),
                    asset_class=resolve.classify_asset(obj.raw_symbol, obj.name)))
            return HoldingsResult(
                fund_symbol=value["fund_symbol"], fund_name=value["fund_name"],
                fund_type=value["fund_type"], holdings=holdings,
                warnings=list(value["warnings"]), stock_position=value.get("stock_position"))
        self._polite()
        hr = fetch_holdings(fund, top_n=top_n, ticker_factory=self._memo)
        self.cache.put(key, to_jsonable(dataclasses.asdict(hr)
                                        if dataclasses.is_dataclass(hr) else hr))
        return hr

    def quote(self, symbol: str) -> Quote | None:
        key = f"quote:{symbol}"
        hit, value = self.cache.get(key, config.TTL_QUOTES_S)
        if hit:
            return quote_from_dict(value)
        self._polite()
        q = fetch_quote(symbol, ticker_factory=self._memo)
        self.cache.put(key, to_jsonable(q) if q is not None else None)
        return q

    def target(self, symbol: str) -> PriceTarget | None:
        key = f"target:{symbol}"
        hit, value = self.cache.get(key, config.TTL_TARGETS_S)
        if hit:
            return target_from_dict(value)
        self._polite()
        t = get_target(symbol, self.providers)
        self.cache.put(key, to_jsonable(t) if t is not None else None)
        return t

    # ---------------- pipeline ----------------

    def run_fund(self, symbol: str, top_n: int, min_analysts: int) -> FundReport:
        hr = self.holdings(symbol, top_n)
        rows = []
        for holding in hr.holdings:
            aliased = False
            if holding.symbol in self.aliases or (holding.raw_symbol or "") in self.aliases:
                new = self.aliases.get(holding.symbol) or self.aliases[holding.raw_symbol]
                holding = dataclasses.replace(holding, symbol=new)
                aliased = True
            quote = None
            target = None
            if holding.asset_class == "equity" and holding.symbol is not None:
                quote = self.quote(holding.symbol)
                target = self.target(holding.symbol)
            row = build_row(holding, quote, target, min_analysts=min_analysts)
            if aliased:
                row.flags.append("aliased")
            rows.append(row)
        warnings = list(hr.warnings)
        if hr.stock_position is not None and hr.stock_position < 0.5:
            warnings.append(f"fund is only {hr.stock_position:.0%} equities — top-holdings "
                            "target analysis covers a minority of what it owns")
        return aggregate(hr.fund_symbol, hr.fund_name, hr.fund_type, rows, warnings,
                         top_n=top_n)


def estimate_network_calls(n_funds: int, top_n: int) -> int:
    """Worst-case cold estimate: holdings + (quote+target) per holding, per fund."""
    return n_funds * (1 + 2 * top_n)
