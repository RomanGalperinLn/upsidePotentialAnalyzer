"""Snapshot-history tests (§3): SQLite round-trip, migration, threading,
degrade-on-failure, and the delta-attribution math with hand-computed fixtures.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest

from fund_analyzer import history
from fund_analyzer.core import DeltaAttribution, attribute_change, delta_driver_text
from fund_analyzer.engine import snapshot_and_delta
from fund_gui_logic import delta_line, history_chart_series, history_table_rows


def _result(fund="QQQ", blended=0.30, rows_ext=None):
    return {
        "fund": fund,
        "rows": [("NVDA", 0.076, 202.8, 294.0, 0.4497)],
        "rows_ext": rows_ext
        if rows_ext is not None
        else [
            {
                "symbol": "NVDA",
                "weight": 0.076,
                "price": 202.8,
                "target": 294.0,
                "target_low": 175.0,
                "target_high": 325.0,
                "upside": 0.4497,
                "n_analysts": 40,
                "flags": [],
            }
        ],
        "blended_upside": blended,
        "coverage": 0.45,
        "top_n_weight": 0.45,
        "holdings_source": "issuer file (test)",
        "depth_desc": "top 1",
        "holdings_as_of": "2026-07-17",
        "target_stats_used": ["median"],
        "hhi": 0.0058,
        "effective_n": 1.0,
    }


class TestSchemaAndRoundTrip:
    def test_migration_from_empty_db_sets_user_version(self, tmp_path):
        db = tmp_path / "history.db"
        conn = history.connect(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == history.SCHEMA_VERSION
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        assert {"runs", "run_holdings"} <= tables

    def test_migration_idempotent(self, tmp_path):
        db = tmp_path / "history.db"
        history.connect(db).close()
        history.connect(db).close()  # re-open: migrations must not re-run/fail

    def test_wal_mode_enabled(self, tmp_path):
        conn = history.connect(tmp_path / "history.db")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()
        assert mode.lower() == "wal"

    def test_snapshot_write_read_round_trip(self, tmp_path):
        db = tmp_path / "history.db"
        run_id = history.record_run(db, _result(), ts_utc="2026-07-01T12:00:00+00:00")
        assert run_id is not None
        runs = history.runs_for_fund(db, "QQQ")
        assert len(runs) == 1
        assert runs[0].blended_upside == pytest.approx(0.30)
        assert runs[0].holdings_as_of == "2026-07-17"
        holdings = history.run_holdings(db, run_id)
        assert len(holdings) == 1
        assert holdings[0]["symbol"] == "NVDA"
        assert holdings[0]["target"] == pytest.approx(294.0)

    def test_list_funds_distinct_sorted(self, tmp_path):
        db = tmp_path / "history.db"
        history.record_run(db, _result("QQQ"))
        history.record_run(db, _result("QQQ"))
        history.record_run(db, _result("ARKK"))
        assert history.list_funds(db) == ["ARKK", "QQQ"]

    def test_insert_from_worker_thread(self, tmp_path):
        # §3.2: connections are per-thread; record_run opens its own inside
        # whichever thread performs the insert.
        db = tmp_path / "history.db"
        outcome: list[int | None] = []
        thread = threading.Thread(
            target=lambda: outcome.append(history.record_run(db, _result()))
        )
        thread.start()
        thread.join()
        assert outcome[0] is not None
        assert len(history.runs_for_fund(db, "QQQ")) == 1

    def test_corrupt_db_degrades_to_none(self, tmp_path):
        db = tmp_path / "history.db"
        db.write_bytes(b"this is not a sqlite file")
        assert history.record_run(db, _result()) is None  # logged, not raised
        assert history.list_funds(db) == []

    def test_unwritable_path_degrades(self, tmp_path):
        blocker = tmp_path / "blocked"
        blocker.write_text("file, not dir")
        db = blocker / "history.db"  # parent is a file → mkdir fails
        assert history.record_run(db, _result()) is None


# --- Delta attribution (§3.4) -----------------------------------------------


class TestAttribution:
    def test_hand_computed_reconciliation(self):
        # One common holding, weight 0.5:
        #   prev: p0=100, t0=110 → u0 = 0.10
        #   curr: p1=105, t1=120 → u1 ≈ 0.142857
        # target effect = (120−110)/100 = 0.100000
        # price  effect = 110/105 − 110/100 = 1.047619 − 1.1 = −0.052381
        # total  Δu     = 120/105 − 1.10    = 1.142857 − 1.1 =  0.042857
        # residual      = 0.042857 − 0.100000 + 0.052381     = −0.004762
        att = attribute_change(
            prev_rows=[("AAA", 0.5, 100.0, 110.0)],
            curr_rows=[("AAA", 0.5, 105.0, 120.0)],
        )
        assert att is not None
        assert att.total == pytest.approx(120 / 105 - 110 / 100)
        assert att.target_effect == pytest.approx(0.10)
        assert att.price_effect == pytest.approx(110 / 105 - 110 / 100)
        # The two effects plus the residual reconcile to the total exactly.
        assert att.target_effect + att.price_effect + att.residual == pytest.approx(
            att.total, abs=1e-12
        )

    def test_weighted_two_holdings(self):
        att = attribute_change(
            prev_rows=[("A", 0.0, 100.0, 110.0), ("B", 0.0, 50.0, 60.0)],
            curr_rows=[("A", 0.6, 100.0, 120.0), ("B", 0.2, 50.0, 55.0)],
        )
        assert att is not None
        # target effects: A (120−110)/100 = .10; B (55−60)/50 = −.10
        # blended = (0.6·0.10 + 0.2·(−0.10)) / 0.8 = 0.04/0.8 = 0.05
        assert att.target_effect == pytest.approx(0.05)
        assert att.price_effect == pytest.approx(0.0)
        assert att.n_common == 2
        assert att.common_weight == pytest.approx(0.8)

    def test_no_common_holdings_returns_none(self):
        assert (
            attribute_change(
                prev_rows=[("A", 0.5, 100.0, 110.0)],
                curr_rows=[("B", 0.5, 100.0, 110.0)],
            )
            is None
        )

    def test_rows_with_missing_data_skipped(self):
        att = attribute_change(
            prev_rows=[("A", 0.5, 100.0, 110.0), ("C", 0.1, None, 50.0)],
            curr_rows=[("A", 0.5, 100.0, 115.0), ("C", 0.1, 40.0, 50.0)],
        )
        assert att is not None and att.n_common == 1

    @pytest.mark.parametrize(
        "te,pe,expected",
        [
            (0.05, -0.001, "analysts raising targets"),
            (-0.05, 0.001, "analysts cutting targets"),
            (0.001, -0.05, "rising prices"),
            (0.001, 0.05, "falling prices"),
            (0.05, -0.05, "a mix of price moves and target changes"),
        ],
    )
    def test_driver_text(self, te, pe, expected):
        att = DeltaAttribution(
            total=te + pe, target_effect=te, price_effect=pe, residual=0.0,
            common_weight=0.5, n_common=3,
        )
        assert delta_driver_text(att) == expected


class TestSnapshotAndDelta:
    def test_first_run_records_no_delta(self, tmp_path):
        db = tmp_path / "history.db"
        delta = snapshot_and_delta(_result(), db)
        assert delta is None
        assert len(history.runs_for_fund(db, "QQQ")) == 1

    def test_second_run_gets_delta_with_attribution(self, tmp_path):
        db = tmp_path / "history.db"
        first = _result(
            blended=0.10,
            rows_ext=[{
                "symbol": "AAA", "weight": 0.5, "price": 100.0, "target": 110.0,
                "upside": 0.10, "flags": [], "n_analysts": 10,
                "target_low": None, "target_high": None,
            }],
        )
        snapshot_and_delta(first, db)
        second = _result(
            blended=0.142857,
            rows_ext=[{
                "symbol": "AAA", "weight": 0.5, "price": 105.0, "target": 120.0,
                "upside": 0.142857, "flags": [], "n_analysts": 10,
                "target_low": None, "target_high": None,
            }],
        )
        delta = snapshot_and_delta(second, db)
        assert delta is not None
        assert delta["prev_blended"] == pytest.approx(0.10)
        assert delta["target_effect"] == pytest.approx(0.10)
        assert "driver" in delta
        # §A2: two same-basis runs banked seconds apart COALESCE — the delta is
        # still computed (against the prior snapshot, before it is updated in
        # place), but only one current snapshot remains rather than two.
        assert len(history.runs_for_fund(db, "QQQ")) == 1

    def test_history_failure_never_breaks_analysis(self, tmp_path):
        blocked = tmp_path / "f"
        blocked.write_text("not a dir")
        delta = snapshot_and_delta(_result(), blocked / "history.db")
        assert delta is None  # degraded quietly


# --- Display helpers ---------------------------------------------------------


class TestHistoryDisplay:
    def test_delta_line_full(self):
        text = delta_line(
            {
                "prev_ts": "2026-06-30T14:00:00+00:00",
                "prev_blended": 0.093,
                "curr_blended": 0.081,
                "driver": "rising prices",
            }
        )
        assert text == (
            "vs last run (2026-06-30): +9.3% → +8.1% — driven mainly by rising prices"
        )

    def test_delta_line_without_attribution(self):
        text = delta_line({"prev_ts": "2026-06-30", "prev_blended": None, "curr_blended": 0.08})
        assert text.startswith("vs last run (2026-06-30): n/a → +8.0%")

    def test_delta_line_none(self):
        assert delta_line(None) == ""

    def test_history_chart_series_skips_none(self):
        runs = [
            {"ts_utc": "2026-06-01T10:00:00", "blended_upside": 0.10},
            {"ts_utc": "2026-06-15T10:00:00", "blended_upside": None},
            {"ts_utc": "2026-07-01T10:00:00", "blended_upside": 0.12},
        ]
        labels, values = history_chart_series(runs)
        assert labels == ["2026-06-01", "2026-07-01"]
        assert values == pytest.approx([10.0, 12.0])

    def test_history_table_rows_newest_first(self):
        runs = [
            {"ts_utc": "2026-06-01T10:00:00", "blended_upside": 0.10,
             "coverage": 0.4, "depth_desc": "top 10"},
            {"ts_utc": "2026-07-01T10:00:00", "blended_upside": 0.12,
             "coverage": 0.5, "depth_desc": "top 50"},
        ]
        rows = history_table_rows(runs)
        assert rows[0][0].startswith("2026-07-01")
        assert rows[0][1] == "+12.0%"
        assert rows[1][2] == "40.00%"


def test_sqlite3_module_available_for_frozen_build():
    """The PyInstaller build must ship sqlite3 (stdlib, but verify import)."""
    assert sqlite3.sqlite_version_info >= (3, 0)


class TestTurnoverSchemaV5:
    """Phase 1 (turnover): depth signal columns + v4→v5 migration."""

    def _result(self, fund="QQQ", full=True, count=100, as_of="2026-01-01"):
        return {"fund": fund, "holdings_source": "issuer", "depth_desc": "full holdings",
                "holdings_as_of": as_of, "hhi": 0.1, "effective_n": 10.0,
                "holdings_full": full, "total_holdings_count": count,
                "rows_ext": [{"symbol": "NVDA", "weight": 0.08, "price": 200.0, "flags": []},
                             {"symbol": "AAPL", "weight": 0.07, "price": 180.0, "flags": []}]}

    def test_fresh_db_is_v5_with_depth_columns(self, tmp_path):
        conn = history.connect(tmp_path / "h.db")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == history.SCHEMA_VERSION >= 5
        cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        conn.close()
        assert {"holdings_full", "total_holdings_count"} <= cols

    def test_record_and_read_depth_signal(self, tmp_path):
        db = tmp_path / "h.db"
        history.record_run(db, self._result(), ts_utc="2026-01-01T00:00:00Z")
        r = history.runs_for_fund(db, "QQQ")[-1]
        assert r.holdings_full == 1 and r.total_holdings_count == 100
        assert r.holdings_as_of == "2026-01-01"

    def test_migration_v4_to_v5_preserves_rows(self, monkeypatch, tmp_path):
        db = tmp_path / "h.db"
        # Build the DB at v4 and insert a v4-era row with the v4 column set
        # (record_run in production only ever runs post-migration, so a raw
        # insert is the faithful "pre-existing row" the migration must keep).
        monkeypatch.setattr(history, "SCHEMA_VERSION", 4)
        conn = history.connect(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert "holdings_full" not in {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        conn.execute("INSERT INTO runs (ts_utc, fund, holdings_as_of) VALUES (?,?,?)",
                     ("2025-01-01T00:00:00Z", "SPY", "2025-01-01"))
        conn.commit()
        conn.close()

        monkeypatch.setattr(history, "SCHEMA_VERSION", 5)
        conn = history.connect(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        conn.close()
        assert {"holdings_full", "total_holdings_count"} <= cols
        rows = history.runs_for_fund(db, "SPY")
        assert rows and rows[0].holdings_full is None  # old row: new cols default NULL

    def test_holdings_full_none_when_unknown(self, tmp_path):
        db = tmp_path / "h.db"
        history.record_run(db, {"fund": "QQQ", "rows_ext": [{"symbol": "X", "weight": 1.0}]})
        r = history.runs_for_fund(db, "QQQ")[-1]
        assert r.holdings_full is None       # not fabricated to 0/1
