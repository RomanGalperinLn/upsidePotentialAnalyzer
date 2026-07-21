"""Engine signal orchestration + DB v3 migration tests (§4, §8). Offline."""

from __future__ import annotations

import json
import sqlite3

import pytest

import fund_analyzer.engine as engine_mod
from fund_analyzer import history
from fund_analyzer.cache import NullCache
from fund_analyzer.config import Config
from fund_analyzer.engine import estimate_signal_calls, fetch_signals
from fund_analyzer.providers.fmp import FmpClient

from .test_fmp import KEY, FakeFetcher


@pytest.fixture
def config(monkeypatch):
    """Pin engine config for tests (never touch the user's config.json)."""
    cfg = Config(fmp_api_key=KEY, fmp_call_budget=250, enable_momentum=True, max_workers=2)
    monkeypatch.setattr(engine_mod, "_config", cfg)
    yield cfg
    monkeypatch.setattr(engine_mod, "_config", None)


def _fake_client(responses=None, rate=6000) -> FmpClient:
    canned = {
        "stable/grades-consensus": [
            {"strongBuy": 5, "buy": 5, "hold": 0, "sell": 0, "strongSell": 0}
        ],
        "stable/insider-trading/statistics": [
            {"year": 2026, "quarter": 2, "acquiredTransactions": 2,
             "disposedTransactions": 1, "totalAcquired": 300, "totalDisposed": 100}
        ],
        "stable/institutional-ownership": [
            {"investorsHolding": 210, "investorsHoldingChange": 10,
             "ownershipPercent": 60.0, "date": "2026-03-31"}
        ],
        "stable/ratios": [{"grossProfitMargin": 0.5, "date": "2025-12-31"}],
        "stable/key-metrics": [{"returnOnEquity": 0.2}],
        "stable/profile": [{"sector": "Technology"}],
        "stable/price-target-consensus": [{"targetMedian": 120.0}],
        "stable/quote": [{"price": 100.0, "priceAvg200": 90.0}],
    }
    if responses is not None:
        canned = responses
    return FmpClient(KEY, cache=NullCache(), rate_limit_per_min=rate,
                     fetcher=FakeFetcher(canned), sleep=lambda s: None)


def _result(n=2):
    return {
        "fund": "QQQ",
        "run_id": None,
        "rows_ext": [
            {"symbol": f"S{i}", "weight": 0.1, "upside": 0.10, "price": 100.0,
             "flags": []}
            for i in range(n)
        ],
    }


class TestFetchSignals:
    def test_explicit_fmp_without_key_degrades_with_reason(
        self, config, monkeypatch, tmp_path
    ):
        # Demanding FMP without a key is an honest failure. (Plain "no key"
        # now falls back to the FREE Yahoo source — selection logic is
        # covered in test_yahoo_signals.TestSourceSelection, and the
        # end-to-end free path in TestEngineWithFreeSource.)
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        config.fmp_api_key = ""
        config.signals_provider = "fmp"
        payload = fetch_signals(_result(), history_db=tmp_path / "h.db")
        assert payload["available"] is False
        assert "no FMP key is configured" in payload["reason"]

    def test_over_budget_requires_confirmation(self, config, tmp_path):
        config.fmp_call_budget = 3  # 2 symbols × 8 calls = 16 > 3
        client = _fake_client()
        payload = fetch_signals(_result(), history_db=tmp_path / "h.db", client=client)
        assert payload["available"] is False and payload["over_budget"] is True
        assert payload["estimated_calls"] == 16
        assert client.call_count == 0  # governor fired BEFORE any call
        confirmed = fetch_signals(
            _result(), history_db=tmp_path / "h.db", client=client,
            confirm_over_budget=True,
        )
        assert confirmed["available"] is True

    def test_estimate_matches_counted_fake_run(self, config, tmp_path):
        client = _fake_client()
        payload = fetch_signals(_result(3), history_db=tmp_path / "h.db", client=client)
        assert payload["available"] is True
        assert client.call_count == estimate_signal_calls(3, enable_momentum=True)

    def test_happy_path_scores_and_rollup(self, config, tmp_path):
        payload = fetch_signals(
            _result(), history_db=tmp_path / "h.db", client=_fake_client()
        )
        assert payload["available"] is True
        score = payload["scores"]["S0"]
        assert score["percentile"] is not None
        keys = {c["key"] for c in score["components"]}
        assert {"analyst", "insider", "institutional", "fundamentals", "momentum"} <= keys
        rollup = payload["rollup"]
        assert rollup["insider_buying_count"] == 2
        assert rollup["institutional_rising_count"] == 2
        assert "factor screen" in payload["caveat"]
        assert payload["weights"] == config.signal_weights

    def test_auth_error_mid_fetch_degrades(self, config, tmp_path):
        import urllib.error, io

        client = _fake_client(
            {"stable/grades-consensus": urllib.error.HTTPError("u", 401, "x", None, io.BytesIO(b"{}"))}
        )
        payload = fetch_signals(_result(), history_db=tmp_path / "h.db", client=client)
        assert payload["available"] is False
        assert "key missing/invalid" in payload["reason"]

    def test_progress_monotonic(self, config, tmp_path):
        seen: list[int] = []
        fetch_signals(
            _result(4), history_db=tmp_path / "h.db", client=_fake_client(),
            progress=lambda i, n, s: seen.append(i),
        )
        assert sorted(seen) == [1, 2, 3, 4]

    def test_non_equity_rows_skipped(self, config, tmp_path):
        result = _result(1)
        result["rows_ext"].append(
            {"symbol": "CASH", "weight": 0.05, "upside": None, "price": None,
             "flags": ["non-equity"]}
        )
        payload = fetch_signals(result, history_db=tmp_path / "h.db", client=_fake_client())
        assert "CASH" not in payload["scores"]

    def test_signals_persist_to_run_row(self, config, tmp_path):
        db = tmp_path / "h.db"
        result = _result()
        result["rows"] = [("S0", 0.1, 100.0, 110.0, 0.10), ("S1", 0.1, 100.0, 110.0, 0.10)]
        result["blended_upside"] = 0.10
        result["coverage"] = 0.2
        result["top_n_weight"] = 0.2
        run_id = history.record_run(db, result)
        result["run_id"] = run_id
        fetch_signals(result, history_db=db, client=_fake_client())
        rows = history.run_holdings(db, run_id)
        conn = history.connect(db)
        stored = conn.execute(
            "SELECT composite, composite_pct, signals_json FROM run_holdings WHERE run_id=?",
            (run_id,),
        ).fetchall()
        rollup_json = conn.execute(
            "SELECT rollup_json FROM runs WHERE id=?", (run_id,)
        ).fetchone()[0]
        conn.close()
        assert len(rows) == 2
        assert all(r["composite"] is not None for r in stored)
        assert json.loads(rollup_json)["n_scored"] == 2
        breakdown = json.loads(stored[0]["signals_json"])
        assert breakdown["weights_configured"]  # reconstructable (§1.1)


class TestMigrationV2ToV3:
    def _make_v1_db(self, path):
        """Build a schema-v1 DB (app v2 era) with one populated run."""
        conn = sqlite3.connect(str(path))
        for statement in history.MIGRATIONS[1]:
            conn.execute(statement)
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO runs (ts_utc, fund, blended_upside, coverage, top_n_weight)"
            " VALUES ('2026-06-01T10:00:00', 'QQQ', 0.25, 0.4, 0.45)"
        )
        conn.execute(
            "INSERT INTO run_holdings (run_id, symbol, weight, price, target, upside)"
            " VALUES (1, 'NVDA', 0.076, 200.0, 290.0, 0.45)"
        )
        conn.commit()
        conn.close()

    def test_migration_preserves_rows_and_adds_columns(self, tmp_path):
        db = tmp_path / "history.db"
        self._make_v1_db(db)
        conn = history.connect(db)  # migrates 1 → current schema
        assert conn.execute("PRAGMA user_version").fetchone()[0] == history.SCHEMA_VERSION
        run = conn.execute("SELECT fund, blended_upside, rollup_json FROM runs").fetchone()
        holding = conn.execute(
            "SELECT symbol, upside, composite, composite_pct FROM run_holdings"
        ).fetchone()
        conn.close()
        assert run["fund"] == "QQQ" and run["blended_upside"] == pytest.approx(0.25)
        assert run["rollup_json"] is None  # new column, empty for old runs
        assert holding["symbol"] == "NVDA" and holding["upside"] == pytest.approx(0.45)
        assert holding["composite"] is None

    def test_attach_signals_never_raises_on_missing_run(self, tmp_path):
        db = tmp_path / "history.db"
        assert history.attach_signals(db, None, {}, {}) is False
        assert history.attach_signals(db, 999, {"X": {"composite": 0.1}}, {}) in (True, False)
