"""Phase 8 — SQLite persistence for saved portfolios (§10)."""

from __future__ import annotations

import sqlite3

from fund_analyzer import history


def test_save_load_roundtrip(tmp_path):
    db = tmp_path / "h.db"
    positions = [{"ticker": "AAPL", "shares": 10}, {"ticker": "MSFT", "shares": 5}]
    pid = history.save_portfolio(db, "My Portfolio", positions, as_of="2024-01-15", fmt="A")
    assert pid > 0
    loaded = history.load_portfolio(db, "My Portfolio")
    assert loaded["positions"] == positions
    assert loaded["as_of"] == "2024-01-15" and loaded["format"] == "A"
    assert history.list_portfolios(db) == ["My Portfolio"]


def test_upsert_updates_in_place(tmp_path):
    db = tmp_path / "h.db"
    history.save_portfolio(db, "P", [{"ticker": "A", "shares": 1}])
    history.save_portfolio(db, "P", [{"ticker": "B", "shares": 2}])   # same name
    assert history.list_portfolios(db) == ["P"]                        # not duplicated
    assert history.load_portfolio(db, "P")["positions"][0]["ticker"] == "B"


def test_snapshots_over_time(tmp_path):
    db = tmp_path / "h.db"
    history.save_portfolio(db, "P", [{"ticker": "A", "shares": 1}])
    history.record_portfolio_snapshot(db, "P", {"total_value": 1000, "mean_annual": 0.1,
                                                "std_annual": 0.2, "sharpe": 0.5,
                                                "beta": 1.0, "effective_n": 3.0})
    history.record_portfolio_snapshot(db, "P", {"total_value": 1100, "mean_annual": 0.12,
                                                "std_annual": 0.21, "sharpe": 0.55,
                                                "beta": 1.05, "effective_n": 3.1})
    snaps = history.portfolio_snapshots(db, "P")
    assert len(snaps) == 2
    assert snaps[0]["total_value"] == 1000 and snaps[1]["total_value"] == 1100


def test_load_missing_returns_none(tmp_path):
    assert history.load_portfolio(tmp_path / "h.db", "nope") is None


def test_migration_from_v2_adds_portfolio_tables(tmp_path):
    # Build a v2 database (runs/run_holdings, user_version=2) then open via connect.
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    for stmt in history.MIGRATIONS[1] + history.MIGRATIONS[2]:
        conn.execute(stmt)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    # opening through connect() runs migration 3
    conn = history.connect(db)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == history.SCHEMA_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "portfolios" in tables and "portfolio_snapshots" in tables
    finally:
        conn.close()
