"""Key-free Yahoo signals provider tests — fake Ticker, no network."""

from __future__ import annotations

import pandas as pd
import pytest

import fund_analyzer.engine as engine_mod
from fund_analyzer.cache import Cache, NullCache
from fund_analyzer.config import Config
from fund_analyzer.core import institutional_subscore
from fund_analyzer.engine import build_signals_client
from fund_analyzer.providers.fmp import FmpClient
from fund_analyzer.providers.yahoo_signals import YahooSignalsProvider

from .test_fmp import KEY


class FakeTicker:
    """Mimics the yfinance surfaces verified live on 2026-07-20."""

    def __init__(self, symbol: str, **overrides):
        self.symbol = symbol
        self._overrides = overrides
        FakeTicker.created.append(symbol)

    created: list[str] = []

    @property
    def recommendations(self):
        if "recommendations" in self._overrides:
            return self._overrides["recommendations"]
        return pd.DataFrame(
            [
                {"period": "0m", "strongBuy": 6, "buy": 23, "hold": 15, "sell": 2, "strongSell": 1},
                {"period": "-1m", "strongBuy": 6, "buy": 22, "hold": 16, "sell": 1, "strongSell": 2},
            ]
        )

    @property
    def insider_purchases(self):
        if "insider_purchases" in self._overrides:
            return self._overrides["insider_purchases"]
        return pd.DataFrame(
            [
                {"Insider Purchases Last 6m": "Purchases", "Shares": 443163.0, "Trans": 18},
                {"Insider Purchases Last 6m": "Sales", "Shares": 397875.0, "Trans": 7},
                {"Insider Purchases Last 6m": "Net Shares Purchased (Sold)", "Shares": 45288.0, "Trans": 25},
            ]
        )

    @property
    def institutional_holders(self):
        if "institutional_holders" in self._overrides:
            return self._overrides["institutional_holders"]
        return pd.DataFrame(
            [
                {"Date Reported": "2026-03-31", "Holder": "A", "pctHeld": 0.07, "pctChange": -0.0086},
                {"Date Reported": "2026-03-31", "Holder": "B", "pctHeld": 0.06, "pctChange": 1.0},
                {"Date Reported": "2026-03-31", "Holder": "C", "pctHeld": 0.04, "pctChange": 0.03},
                {"Date Reported": "2026-03-31", "Holder": "D", "pctHeld": 0.02, "pctChange": 0.0},
            ]
        )

    @property
    def major_holders(self):
        # Index is UNNAMED in yfinance → reset_index() yields "index".
        return pd.DataFrame(
            {"Value": [0.01631, 0.66203]},
            index=["insidersPercentHeld", "institutionsPercentHeld"],
        )

    @property
    def info(self):
        if "info" in self._overrides:
            return self._overrides["info"]
        return {
            "trailingPE": 40.5, "forwardPE": 34.6, "trailingPegRatio": 2.68,
            "grossMargins": 0.478, "profitMargins": 0.271, "returnOnEquity": 1.41,
            "revenueGrowth": 0.166, "debtToEquity": 79.5, "sector": "Technology",
            "marketCap": 4.9e12, "twoHundredDayAverage": 274.2, "currentPrice": 333.74,
            "targetMedianPrice": 325.0, "targetMeanPrice": 318.2,
        }


def _provider(cache=None, **overrides) -> YahooSignalsProvider:
    FakeTicker.created = []
    return YahooSignalsProvider(
        cache=cache if cache is not None else NullCache(),
        ticker_factory=lambda s: FakeTicker(s, **overrides),
    )


class TestCapabilities:
    def test_available_without_key(self):
        assert _provider().available() is True

    def test_analyst_grades_uses_current_period(self):
        grades = _provider().get_analyst_grades("AAPL")
        assert grades["strong_buy"] == 6 and grades["buy"] == 23
        assert grades["period"] == "0m"  # not the -1m row
        assert "Yahoo" in grades["source"]

    def test_no_tipranks_fields_fabricated(self):
        grades = _provider().get_analyst_grades("AAPL")
        assert not any(str(k).startswith("tipranks") for k in grades)

    def test_insider_aggregate_in_shares(self):
        stats = _provider().get_insider_stats("AAPL")
        assert stats["buy_count"] == 18 and stats["sell_count"] == 7
        assert stats["buy_volume"] == pytest.approx(443163.0)
        assert stats["volume_unit"] == "shares"  # NOT usd — labeled honestly
        assert stats["window_months"] == 6

    def test_insider_window_is_yahoos_fixed_6m_regardless_of_arg(self):
        stats = _provider().get_insider_stats("AAPL", months=12)
        assert stats["window_months"] == 6  # never implies a window we lack

    def test_institutional_net_direction_hand_computed(self):
        inst = _provider().get_institutional("AAPL")
        # 4 holders: 2 up (1.0, 0.03), 1 down (-0.0086), 1 flat (0.0)
        assert inst["holders_increasing"] == 2
        assert inst["holders_decreasing"] == 1
        assert inst["holders_disclosed"] == 4
        assert inst["as_of"] == "2026-03-31"
        # synthesized so the shared sub-score formula == net/n = (2-1)/4 = 0.25
        assert inst["investors"] == 5 and inst["investors_prev"] == 4
        score = institutional_subscore(inst)
        assert score.raw["qoq_change"] == pytest.approx(0.25)

    def test_ownership_percent_parsed_from_unnamed_index(self):
        inst = _provider().get_institutional("AAPL")
        assert inst["ownership_pct"] == pytest.approx(66.203, abs=0.01)

    def test_fundamentals_debt_equity_converted_from_percent(self):
        fundamentals = _provider().get_fundamentals("AAPL")
        assert fundamentals["debt_equity"] == pytest.approx(0.795)  # 79.5% → ratio
        assert fundamentals["sector"] == "Technology"
        assert fundamentals["peg"] == pytest.approx(2.68)

    def test_quote_carries_200d_for_momentum(self):
        quote = _provider().get_quote("AAPL")
        assert quote["price_avg_200"] == pytest.approx(274.2)
        assert quote["market_cap"] == pytest.approx(4.9e12)

    def test_empty_frames_yield_none_not_zero(self):
        provider = _provider(
            recommendations=pd.DataFrame(),
            insider_purchases=pd.DataFrame(),
            institutional_holders=pd.DataFrame(),
            info={},
        )
        assert provider.get_analyst_grades("X") is None
        assert provider.get_insider_stats("X") is None
        assert provider.get_institutional("X") is None
        assert provider.get_fundamentals("X") is None

    def test_raising_surface_degrades_to_none(self):
        class Boom:
            @property
            def recommendations(self):
                raise RuntimeError("yahoo hiccup")

        provider = YahooSignalsProvider(cache=NullCache(), ticker_factory=lambda s: Boom())
        assert provider.get_analyst_grades("X") is None

    def test_caching_avoids_refetch(self, tmp_path):
        provider = _provider(cache=Cache(tmp_path))
        provider.get_analyst_grades("AAPL")
        first = provider.call_count
        provider.get_analyst_grades("AAPL")
        assert provider.call_count == first

    def test_failures_not_cached(self, tmp_path):
        cache = Cache(tmp_path)
        empty = _provider(cache=cache, recommendations=pd.DataFrame())
        assert empty.get_analyst_grades("AAPL") is None
        good = _provider(cache=cache)
        assert good.get_analyst_grades("AAPL") is not None  # refetched


class TestSourceSelection:
    @pytest.fixture(autouse=True)
    def _reset(self, monkeypatch):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        yield
        monkeypatch.setattr(engine_mod, "_config", None)

    def test_auto_without_key_uses_free_yahoo(self, tmp_path):
        client = build_signals_client(Config(), Cache(tmp_path))
        assert isinstance(client, YahooSignalsProvider)
        assert client.metered is False  # no credits → no budget gating

    def test_auto_with_key_prefers_fmp(self, tmp_path):
        client = build_signals_client(Config(fmp_api_key=KEY), Cache(tmp_path))
        assert isinstance(client, FmpClient)

    def test_explicit_yahoo_ignores_key(self, tmp_path):
        client = build_signals_client(
            Config(signals_provider="yahoo", fmp_api_key=KEY), Cache(tmp_path)
        )
        assert isinstance(client, YahooSignalsProvider)

    def test_explicit_fmp_without_key_fails_honestly(self, tmp_path):
        client = build_signals_client(Config(signals_provider="fmp"), Cache(tmp_path))
        assert client is None  # caller surfaces the "add a key" message


class TestEngineWithFreeSource:
    def test_fetch_signals_key_free_end_to_end(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        monkeypatch.setattr(engine_mod, "_config", Config(max_workers=2))
        result = {
            "fund": "XLK", "run_id": None,
            "rows_ext": [
                {"symbol": "AAPL", "weight": 0.2, "upside": 0.1, "price": 333.74, "flags": []},
                {"symbol": "NVDA", "weight": 0.3, "upside": 0.2, "price": 202.81, "flags": []},
            ],
        }
        payload = engine_mod.fetch_signals(
            result, history_db=tmp_path / "h.db", client=_provider()
        )
        assert payload["available"] is True
        assert payload["metered"] is False
        assert "no API key" in payload["source"]
        for score in payload["scores"].values():
            rebuilt = sum(
                score["weights_used"].get(c["key"], 0.0) * c["score"]
                for c in score["components"]
                if c["available"]
            )
            assert rebuilt == pytest.approx(score["composite"])

    def test_budget_never_gates_unmetered_source(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        monkeypatch.setattr(engine_mod, "_config", Config(fmp_call_budget=1, max_workers=2))
        result = {
            "fund": "X", "run_id": None,
            "rows_ext": [
                {"symbol": f"S{i}", "weight": 0.1, "upside": 0.1, "price": 100.0, "flags": []}
                for i in range(5)
            ],
        }
        payload = engine_mod.fetch_signals(
            result, history_db=tmp_path / "h.db", client=_provider()
        )
        assert payload["available"] is True  # free source → no confirmation
