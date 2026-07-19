"""Concurrency contract tests (§6.2) — no wall-clock assertions, no network."""

from __future__ import annotations

import random
import time

import pytest

from fund_analyzer.core import (
    FLAG_ERROR,
    Holding,
    analyze,
    fetch_quotes,
)
from fund_analyzer.providers.base import HoldingsResult

from .conftest import FakeProvider, equity_quote


class SleepyProvider(FakeProvider):
    """Returns quotes after a random small sleep — forces out-of-order completion."""

    def get_quote(self, symbol):
        time.sleep(random.uniform(0.001, 0.02))
        return super().get_quote(symbol)


def _provider(n: int = 12) -> SleepyProvider:
    holdings = [Holding(f"S{i:02d}", 0.05) for i in range(n)]
    quotes = {
        f"S{i:02d}": equity_quote(f"S{i:02d}", price=100.0, target=100.0 + i)
        for i in range(n)
    }
    return SleepyProvider(fund_type="ETF", holdings=holdings, quotes=quotes)


class TestFetchQuotesConcurrent:
    def test_order_preserved_despite_random_completion(self):
        provider = _provider()
        analyzed = provider.holdings
        quotes = fetch_quotes(analyzed, provider, max_workers=4)
        assert [q.symbol for q in quotes] == [h.symbol for h in analyzed]
        # Values line up with their rows, not with completion order.
        assert [q.target for q in quotes] == [100.0 + i for i in range(12)]

    def test_progress_each_index_exactly_once_monotonic(self):
        provider = _provider()
        counts: list[int] = []
        fetch_quotes(
            provider.holdings,
            provider,
            max_workers=4,
            progress=lambda i, n, s: counts.append(i),
        )
        assert counts == sorted(counts)  # monotonically increasing
        assert sorted(counts) == list(range(1, 13))  # each of 1..n exactly once

    def test_one_failing_task_isolated(self):
        provider = _provider()
        provider.raise_for = {"S05"}
        quotes = fetch_quotes(provider.holdings, provider, max_workers=4)
        assert quotes[5].error is not None
        assert all(q.error is None for i, q in enumerate(quotes) if i != 5)

    def test_non_equity_rows_skip_fetch_but_count_in_progress(self):
        holdings = [
            Holding("AAA", 0.30, asset_class="Equity"),
            Holding("CASH", 0.05, asset_class="Cash"),
            Holding("BBB", 0.20, asset_class="Equity"),
        ]
        provider = FakeProvider(
            holdings=holdings,
            quotes={
                "AAA": equity_quote("AAA", price=100.0, target=110.0),
                "BBB": equity_quote("BBB", price=50.0, target=60.0),
            },
        )
        seen: list[int] = []
        quotes = fetch_quotes(
            holdings, provider, max_workers=4, progress=lambda i, n, s: seen.append(i)
        )
        assert sorted(seen) == [1, 2, 3]
        assert provider.quote_calls.count("CASH") == 0  # no lookup burned
        assert quotes[1].quote_type == "CASH"  # synthetic non-equity quote

    def test_sequential_path_unchanged_with_delay(self):
        provider = _provider(3)
        sleeps: list[float] = []
        fetch_quotes(
            provider.holdings, provider, max_workers=1, delay=0.3, sleep=sleeps.append
        )
        assert sleeps == [0.3, 0.3]  # n-1 pauses, exactly like v1


class TestAnalyzeWithChain:
    """resolve_holdings + analyze() integration with fake chain sources."""

    class FullSource:
        name = "issuer"

        def __init__(self, holdings, as_of="2026-07-17", fail=False, registered=True):
            self._holdings = holdings
            self._as_of = as_of
            self._fail = fail
            self._registered = registered

        def covers(self, ticker):
            return self._registered

        def fetch(self, ticker):
            if self._fail or not self._registered:
                return None
            return HoldingsResult(
                holdings=list(self._holdings),
                source="issuer file (test)",
                full=True,
                as_of=self._as_of,
            )

    class TopTenSource:
        name = "yahoo-top10"

        def __init__(self, provider):
            self._provider = provider

        def covers(self, ticker):
            return True

        def fetch(self, ticker):
            return HoldingsResult(
                holdings=self._provider.get_holdings(ticker),
                source="Yahoo top-10",
                full=False,
                as_of=None,
            )

    def _full_holdings(self):
        rows = [Holding(f"E{i}", 0.08, asset_class="Equity") for i in range(10)]
        rows.append(Holding("CASH", 0.05, asset_class="Cash"))
        rows.append(Holding("NEG", -0.01, asset_class="Cash and/or Derivatives"))
        return rows

    def _quote_provider(self):
        return FakeProvider(
            fund_type="ETF",
            holdings=[Holding("E0", 0.08)],  # only used by top-10 fallback
            quotes={
                f"E{i}": equity_quote(f"E{i}", price=100.0, target=110.0)
                for i in range(10)
            },
        )

    def test_full_source_used_with_depth_and_as_of(self):
        chain = [self.FullSource(self._full_holdings()), self.TopTenSource(self._quote_provider())]
        report = analyze(
            "FUND",
            self._quote_provider(),
            holdings_chain=chain,
            depth={"coverage_target": 0.90},
            delay=0.0,
        )
        assert report.holdings_full is True
        assert report.holdings_as_of == "2026-07-17"
        assert report.holdings_source == "issuer file (test)"
        assert report.total_holdings_count == 12
        # negative row never analyzed; tail = total − analyzed
        assert report.unanalyzed_tail == pytest.approx(
            report.total_weight - report.top_n_weight
        )
        assert "top" in report.depth_desc

    def test_registered_but_failing_source_notes_fallback(self):
        chain = [
            self.FullSource([], fail=True, registered=True),
            self.TopTenSource(self._quote_provider()),
        ]
        report = analyze("FUND", self._quote_provider(), holdings_chain=chain, delay=0.0)
        assert report.holdings_source == "Yahoo top-10"
        assert any("fell back" in w for w in report.warnings)

    def test_unregistered_source_falls_back_silently(self):
        chain = [
            self.FullSource([], registered=False),
            self.TopTenSource(self._quote_provider()),
        ]
        report = analyze("FUND", self._quote_provider(), holdings_chain=chain, delay=0.0)
        assert report.holdings_source == "Yahoo top-10"
        assert not any("fell back" in w for w in report.warnings)

    def test_error_rows_still_isolated_under_concurrency(self):
        provider = self._quote_provider()
        provider.raise_for = {"E3"}
        chain = [self.FullSource(self._full_holdings())]
        report = analyze(
            "FUND", provider, holdings_chain=chain, delay=0.0, max_workers=4
        )
        bad = next(r for r in report.rows if r.holding.symbol == "E3")
        assert FLAG_ERROR in bad.quote.flags
        assert report.blended_upside == pytest.approx(0.10)
