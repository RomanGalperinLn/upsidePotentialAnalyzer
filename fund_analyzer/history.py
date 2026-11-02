"""Snapshot history: SQLite persistence for every successful analysis run.

Storage lives in the app-data dir (``%LOCALAPPDATA%/FundAnalyzer/history.db``
frozen, ``~/.fundanalyzer/history.db`` in dev — :mod:`fund_analyzer.paths`).

Threading contract (§ SQLite and threads): connections are PER-THREAD and
never shared. Every public function here opens its own connection, does its
work, and closes it — safe to call from the GUI worker thread. All write
paths are wrapped so a locked/corrupt DB degrades to a logged warning:
history must never break an analysis.

Schema versioning: ``PRAGMA user_version`` + a trivial forward-only migration
runner. Version 0 (fresh file or the app-v1 era, which had no DB) migrates to
version 1 by creating the tables.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 6

#: Forward-only migrations: version N is reached by applying MIGRATIONS[N].
MIGRATIONS: dict[int, list[str]] = {
    6: [
        # No schema change — version 6 triggers the one-time §A2 coalescing of
        # duplicate snapshot clusters (handled in _migrate, not SQL).
    ],
    5: [
        # Turnover/weight-drift needs a clean DEPTH signal per run so the depth
        # guard (top-10 vs full-holdings) never fabricates entries/exits from a
        # depth change alone. depth_desc is free text; these are structured.
        "ALTER TABLE runs ADD COLUMN holdings_full INTEGER",
        "ALTER TABLE runs ADD COLUMN total_holdings_count INTEGER",
    ],
    4: [
        # Per-stock report snapshots (§4.2): one row per generated stock report,
        # enough to diff the next run (target/price/composite/checklist deltas).
        # The full payload rides along as JSON for forward-compatible fields.
        """
        CREATE TABLE IF NOT EXISTS stock_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            ts_utc TEXT NOT NULL,
            as_of TEXT,
            price REAL,
            target REAL,
            upside REAL,
            composite REAL,
            percentile REAL,
            n_analysts INTEGER,
            dispersion REAL,
            grades_json TEXT,
            checklist_json TEXT,
            snapshot_json TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_stock_reports_symbol_ts ON stock_reports(symbol, ts_utc)",
    ],
    3: [
        # v6 portfolios: a saved portfolio (name → parsed positions + as-of) and
        # a snapshot log joining the History machinery (value + stats over time).
        """
        CREATE TABLE IF NOT EXISTS portfolios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            as_of TEXT,
            format TEXT,
            positions_json TEXT NOT NULL,
            created_utc TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
            ts_utc TEXT NOT NULL,
            total_value REAL,
            mean_annual REAL,
            std_annual REAL,
            sharpe REAL,
            beta REAL,
            effective_n REAL,
            stats_json TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_psnap_portfolio_ts ON portfolio_snapshots(portfolio_id, ts_utc)",
    ],
    2: [
        # v3 signals (§4.4): per-holding composite + component breakdown and
        # the fund roll-up, attached after the (optional) signal fetch.
        "ALTER TABLE run_holdings ADD COLUMN composite REAL",
        "ALTER TABLE run_holdings ADD COLUMN composite_pct REAL",
        "ALTER TABLE run_holdings ADD COLUMN signals_json TEXT",
        "ALTER TABLE runs ADD COLUMN rollup_json TEXT",
    ],
    1: [
        """
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT NOT NULL,
            fund TEXT NOT NULL,
            provider TEXT,
            depth_desc TEXT,
            target_source TEXT,
            target_stat TEXT,
            blended_upside REAL,
            coverage REAL,
            top_n_weight REAL,
            holdings_as_of TEXT,
            hhi REAL,
            effective_n REAL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS run_holdings (
            run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
            symbol TEXT NOT NULL,
            weight REAL,
            price REAL,
            target REAL,
            target_low REAL,
            target_high REAL,
            upside REAL,
            n_analysts INTEGER,
            flags TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_runs_fund_ts ON runs(fund, ts_utc)",
        "CREATE INDEX IF NOT EXISTS idx_run_holdings_run ON run_holdings(run_id)",
    ]
}


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection (WAL mode) and apply any pending migrations.

    The caller owns the connection and must not share it across threads.
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _migrate(conn)
    return conn


#: Default snapshot window used by the one-time coalescing migration (§A2). The
#: live path reads the config value; the migration uses this fixed default so the
#: DB upgrade is deterministic regardless of the user's current config.
_MIGRATION_COALESCE_HOURS = 6.0


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply forward-only migrations up to :data:`SCHEMA_VERSION`."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    while current < SCHEMA_VERSION:
        nxt = current + 1
        statements = MIGRATIONS.get(nxt)
        if statements is None:  # pragma: no cover - malformed migration table
            raise RuntimeError(f"no migration defined for schema version {nxt}")
        for statement in statements:
            conn.execute(statement)
        if nxt == 6:
            # §A2 one-time cleanup: collapse the historical duplicate clusters
            # (12 runs seconds apart) that predate snapshot hygiene, keeping the
            # latest per same-basis cluster and preserving distinct-basis rows.
            _coalesce_all(conn, _MIGRATION_COALESCE_HOURS)
        conn.execute(f"PRAGMA user_version = {nxt}")
        conn.commit()
        log.info("history DB migrated to schema version %d", nxt)
        current = nxt


def _coalesce_all(conn: sqlite3.Connection, min_interval_hours: float) -> int:
    """Collapse same-basis runs within the window to their latest row (§A2).

    Returns how many duplicate rows were deleted. Distinct-basis rows and rows
    farther apart than the window are preserved untouched."""
    funds = [r["fund"] for r in conn.execute("SELECT DISTINCT fund FROM runs").fetchall()]
    to_delete: list[int] = []
    for fund in funds:
        rows = conn.execute(
            "SELECT id, ts_utc, depth_desc, provider, holdings_full FROM runs "
            "WHERE fund = ? ORDER BY ts_utc ASC, id ASC", (fund,)).fetchall()
        # Walk oldest→newest; a run joins the open cluster when it shares the
        # basis AND falls within the window of the cluster's latest kept row.
        cluster_basis = None
        cluster_last_ts = None
        cluster_keep = None
        for r in rows:
            b = basis_key(r["depth_desc"], r["provider"], r["holdings_full"])
            gap = _hours_between(r["ts_utc"], cluster_last_ts) if cluster_last_ts else None
            if (cluster_keep is not None and b == cluster_basis
                    and gap is not None and gap < float(min_interval_hours)):
                # same cluster → the older kept row is now a duplicate
                to_delete.append(cluster_keep)
                cluster_keep = int(r["id"])
                cluster_last_ts = r["ts_utc"]
            else:
                cluster_basis, cluster_keep, cluster_last_ts = b, int(r["id"]), r["ts_utc"]
    if to_delete:
        qmarks = ",".join("?" for _ in to_delete)
        conn.execute(f"DELETE FROM run_holdings WHERE run_id IN ({qmarks})", to_delete)
        conn.execute(f"DELETE FROM runs WHERE id IN ({qmarks})", to_delete)
    return len(to_delete)


def coalesce_history(path: str | Path, min_interval_hours: float = 6.0) -> int:
    """Public one-shot coalescing (§A2) — returns rows removed. Never raises."""
    try:
        conn = connect(path)
    except Exception:
        return 0
    try:
        with conn:
            return _coalesce_all(conn, min_interval_hours)
    except Exception:
        log.warning("history coalescing failed", exc_info=True)
        return 0
    finally:
        conn.close()


def attach_signals(
    path: str | Path,
    run_id: int | None,
    scores: dict[str, dict[str, Any]],
    rollup: dict[str, Any],
) -> bool:
    """Attach per-holding signal scores + fund roll-up to a stored run (§4.4).

    Same degradation contract as :func:`record_run`: never raises, opens its
    own connection (safe from the worker thread), returns success.
    """
    if run_id is None:
        return False
    try:
        conn = connect(path)
    except Exception:
        log.warning("history DB unavailable — signals not persisted", exc_info=True)
        return False
    try:
        import json as _json

        with conn:
            conn.execute(
                "UPDATE runs SET rollup_json = ? WHERE id = ?",
                (_json.dumps(rollup), run_id),
            )
            for symbol, score in scores.items():
                conn.execute(
                    """
                    UPDATE run_holdings
                    SET composite = ?, composite_pct = ?, signals_json = ?
                    WHERE run_id = ? AND symbol = ?
                    """,
                    (
                        score.get("composite"),
                        score.get("percentile"),
                        _json.dumps(score),
                        run_id,
                        symbol,
                    ),
                )
        return True
    except Exception:
        log.warning("signal persistence failed for run %s", run_id, exc_info=True)
        return False
    finally:
        conn.close()


def utc_now_iso() -> str:
    """Current UTC time in the format stored in ``runs.ts_utc``."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def basis_key(depth_desc: Any, holdings_source: Any, holdings_full: Any) -> tuple:
    """The comparability basis of a run: depth × provider × full-vs-top (§A2/§A3).

    Two runs share a basis only when all three match — a blended-upside series
    may connect same-basis runs only, and re-analyses that share a basis inside
    the snapshot window coalesce rather than pile up."""
    return (str(depth_desc or ""), str(holdings_source or ""),
            bool(holdings_full) if holdings_full is not None else None)


def _hours_between(a_iso: str | None, b_iso: str | None) -> float | None:
    """Absolute hours between two ISO-8601 UTC timestamps, or None."""
    import datetime as _dt
    if not a_iso or not b_iso:
        return None
    def _parse(s):
        try:
            return _dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        except ValueError:
            return None
    a, b = _parse(a_iso), _parse(b_iso)
    if a is None or b is None:
        return None
    if a.tzinfo is None:
        a = a.replace(tzinfo=_dt.timezone.utc)
    if b.tzinfo is None:
        b = b.replace(tzinfo=_dt.timezone.utc)
    return abs((a - b).total_seconds()) / 3600.0


def _run_columns_values(result: dict[str, Any], target_source: str, mode_key: str,
                        ts: str) -> tuple[list[str], list[Any]]:
    cols = ["ts_utc", "fund", "provider", "depth_desc", "target_source", "target_stat",
            "blended_upside", "coverage", "top_n_weight", "holdings_as_of", "hhi",
            "effective_n", "holdings_full", "total_holdings_count"]
    vals = [
        ts, result["fund"], result.get("holdings_source"), result.get("depth_desc"),
        target_source, ",".join(result.get("target_stats_used") or []) or mode_key,
        result.get("blended_upside"), result.get("coverage"), result.get("top_n_weight"),
        result.get("holdings_as_of"), result.get("hhi"), result.get("effective_n"),
        (1 if result.get("holdings_full") else 0) if result.get("holdings_full") is not None else None,
        result.get("total_holdings_count"),
    ]
    return cols, vals


def record_run(
    path: str | Path,
    result: dict[str, Any],
    target_source: str = "yahoo",
    mode_key: str = "analyst",
    ts_utc: str | None = None,
    min_interval_hours: float = 0.0,
) -> int | None:
    """Record one analysis snapshot; returns the run id.

    Snapshot hygiene (§A2): when ``min_interval_hours`` > 0 and the fund's latest
    snapshot shares this run's BASIS (depth × provider × full-vs-top) and is
    within the window, the latest row is UPDATED in place instead of appending a
    new one — so re-analysing a fund a dozen times in a few minutes leaves one
    current snapshot per basis, not a dozen incomparable rows. A basis change (or
    an older latest) always inserts a new row.

    Never raises: any failure (locked DB, corrupt file, read-only disk) is
    logged and swallowed, returning None — history must never break an
    analysis. Opens its own connection, so it is safe from the worker thread.
    """
    try:
        conn = connect(path)
    except Exception:
        log.warning("history DB unavailable at %s — snapshot skipped", path, exc_info=True)
        return None
    try:
        ts = ts_utc if ts_utc is not None else utc_now_iso()
        cols, vals = _run_columns_values(result, target_source, mode_key, ts)
        with conn:  # transaction
            # -- snapshot hygiene (§A2): update the latest same-basis run inside
            #    the window instead of appending a new incomparable row.
            update_id = None
            if min_interval_hours and min_interval_hours > 0:
                prev = conn.execute(
                    "SELECT id, ts_utc, depth_desc, provider, holdings_full FROM runs "
                    "WHERE fund = ? ORDER BY ts_utc DESC, id DESC LIMIT 1",
                    (result["fund"],)).fetchone()
                if prev is not None:
                    within = _hours_between(ts, prev["ts_utc"])
                    same_basis = basis_key(result.get("depth_desc"),
                                           result.get("holdings_source"),
                                           result.get("holdings_full")) == basis_key(
                        prev["depth_desc"], prev["provider"], prev["holdings_full"])
                    if same_basis and within is not None and within < float(min_interval_hours):
                        update_id = int(prev["id"])
            if update_id is not None:
                conn.execute(
                    f"UPDATE runs SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                    (*vals, update_id))
                conn.execute("DELETE FROM run_holdings WHERE run_id = ?", (update_id,))
                run_id = update_id
            else:
                cursor = conn.execute(
                    f"INSERT INTO runs ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' for _ in cols)})", vals)
                run_id = int(cursor.lastrowid)
            rows_ext = result.get("rows_ext")
            if rows_ext:
                payload = [
                    (
                        run_id,
                        r["symbol"],
                        r.get("weight"),
                        r.get("price"),
                        r.get("target"),
                        r.get("target_low"),
                        r.get("target_high"),
                        r.get("upside"),
                        r.get("n_analysts"),
                        ",".join(r.get("flags") or []),
                    )
                    for r in rows_ext
                ]
            else:  # v1-shaped result: fall back to the 5-tuples
                payload = [
                    (run_id, s, w, p, t, None, None, u, None, "")
                    for (s, w, p, t, u) in result.get("rows", [])
                ]
            conn.executemany(
                """
                INSERT INTO run_holdings (run_id, symbol, weight, price, target,
                                          target_low, target_high, upside,
                                          n_analysts, flags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
        return run_id
    except Exception:
        log.warning("history snapshot failed for %s", result.get("fund"), exc_info=True)
        return None
    finally:
        conn.close()


@dataclass
class RunSummary:
    """One row of the runs table (History tab / delta lookups)."""

    id: int
    ts_utc: str
    fund: str
    blended_upside: float | None
    coverage: float | None
    top_n_weight: float | None
    depth_desc: str | None
    holdings_as_of: str | None
    hhi: float | None
    effective_n: float | None
    holdings_full: int | None = None
    total_holdings_count: int | None = None


def list_funds(path: str | Path) -> list[str]:
    """Distinct funds with at least one snapshot, alphabetical. [] on failure."""
    try:
        conn = connect(path)
    except Exception:
        return []
    try:
        rows = conn.execute("SELECT DISTINCT fund FROM runs ORDER BY fund").fetchall()
        return [r["fund"] for r in rows]
    except Exception:
        log.warning("history list_funds failed", exc_info=True)
        return []
    finally:
        conn.close()


def runs_for_fund(path: str | Path, fund: str) -> list[RunSummary]:
    """All snapshots for one fund, oldest first. [] on failure."""
    try:
        conn = connect(path)
    except Exception:
        return []
    try:
        rows = conn.execute(
            """
            SELECT id, ts_utc, fund, blended_upside, coverage, top_n_weight,
                   depth_desc, holdings_as_of, hhi, effective_n,
                   holdings_full, total_holdings_count
            FROM runs WHERE fund = ? ORDER BY ts_utc ASC, id ASC
            """,
            (fund,),
        ).fetchall()
        return [RunSummary(**dict(r)) for r in rows]
    except Exception:
        log.warning("history runs_for_fund failed", exc_info=True)
        return []
    finally:
        conn.close()


def latest_run(path: str | Path, fund: str) -> RunSummary | None:
    """Most recent snapshot for ``fund``, or None."""
    runs = runs_for_fund(path, fund)
    return runs[-1] if runs else None


def run_holdings(path: str | Path, run_id: int) -> list[dict[str, Any]]:
    """Holdings rows stored with one run. [] on failure."""
    try:
        conn = connect(path)
    except Exception:
        return []
    try:
        rows = conn.execute(
            """
            SELECT symbol, weight, price, target, target_low, target_high,
                   upside, n_analysts, flags
            FROM run_holdings WHERE run_id = ?
            """,
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        log.warning("history run_holdings failed", exc_info=True)
        return []
    finally:
        conn.close()


# --- v6: saved portfolios (§10 persistence) --------------------------------


def save_portfolio(path: str | Path, name: str, positions: list[dict[str, Any]],
                   *, as_of: str | None = None, fmt: str | None = None) -> int:
    """Upsert a named portfolio (its parsed positions + as-of). Returns its id."""
    import json

    conn = connect(path)
    try:
        conn.execute(
            """
            INSERT INTO portfolios (name, as_of, format, positions_json, created_utc)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                as_of=excluded.as_of, format=excluded.format,
                positions_json=excluded.positions_json
            """,
            (name, as_of, fmt, json.dumps(positions), utc_now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT id FROM portfolios WHERE name = ?", (name,)).fetchone()
        return int(row["id"])
    finally:
        conn.close()


def load_portfolio(path: str | Path, name: str) -> dict[str, Any] | None:
    """Load a saved portfolio by name (positions + as_of + format), or None."""
    import json

    try:
        conn = connect(path)
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT id, name, as_of, format, positions_json FROM portfolios WHERE name = ?",
            (name,),
        ).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "name": row["name"], "as_of": row["as_of"],
                "format": row["format"], "positions": json.loads(row["positions_json"])}
    finally:
        conn.close()


def list_portfolios(path: str | Path) -> list[str]:
    """Names of saved portfolios (alphabetical). [] on failure."""
    try:
        conn = connect(path)
    except Exception:
        return []
    try:
        return [r["name"] for r in conn.execute("SELECT name FROM portfolios ORDER BY name")]
    finally:
        conn.close()


def record_portfolio_snapshot(path: str | Path, name: str, stats: dict[str, Any]) -> None:
    """Append a stats snapshot for a saved portfolio (value + moments over time),
    joining the History machinery. No-op if the portfolio isn't saved."""
    import json

    conn = connect(path)
    try:
        row = conn.execute("SELECT id FROM portfolios WHERE name = ?", (name,)).fetchone()
        if row is None:
            return
        conn.execute(
            """
            INSERT INTO portfolio_snapshots
                (portfolio_id, ts_utc, total_value, mean_annual, std_annual, sharpe, beta, effective_n, stats_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (row["id"], utc_now_iso(), stats.get("total_value"), stats.get("mean_annual"),
             stats.get("std_annual"), stats.get("sharpe"), stats.get("beta"),
             stats.get("effective_n"), json.dumps(stats)),
        )
        conn.commit()
    finally:
        conn.close()


def portfolio_snapshots(path: str | Path, name: str) -> list[dict[str, Any]]:
    """All snapshots for a saved portfolio, oldest first. [] on failure."""
    try:
        conn = connect(path)
    except Exception:
        return []
    try:
        row = conn.execute("SELECT id FROM portfolios WHERE name = ?", (name,)).fetchone()
        if row is None:
            return []
        rows = conn.execute(
            """
            SELECT ts_utc, total_value, mean_annual, std_annual, sharpe, beta, effective_n
            FROM portfolio_snapshots WHERE portfolio_id = ? ORDER BY ts_utc
            """,
            (row["id"],),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# --- per-stock report snapshots (§4.2) ---------------------------------------


def record_stock_snapshot(path: str | Path, snapshot: dict[str, Any]) -> bool:
    """Persist one per-stock report snapshot for later change tracking.

    ``snapshot`` is the pure payload from
    :func:`stock_checklist.snapshot_from_data` (symbol, as_of, price, target,
    upside, composite, percentile, n_analysts, dispersion, grades, checklist).
    Never raises — a missing/locked DB just means the next run shows
    "no prior report on record" (§4.2 degradation contract).
    """
    import json

    symbol = str(snapshot.get("symbol") or "").upper()
    if not symbol:
        return False
    try:
        conn = connect(path)
    except Exception:
        log.warning("history DB unavailable — stock snapshot not persisted", exc_info=True)
        return False
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO stock_reports
                    (symbol, ts_utc, as_of, price, target, upside, composite,
                     percentile, n_analysts, dispersion, grades_json, checklist_json, snapshot_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (symbol, utc_now_iso(), snapshot.get("as_of"), snapshot.get("price"),
                 snapshot.get("target"), snapshot.get("upside"), snapshot.get("composite"),
                 snapshot.get("percentile"), snapshot.get("n_analysts"), snapshot.get("dispersion"),
                 json.dumps(snapshot.get("grades") or {}),
                 json.dumps(snapshot.get("checklist") or {}),
                 json.dumps(snapshot)),
            )
        return True
    except Exception:
        log.warning("failed to persist stock snapshot for %s", symbol, exc_info=True)
        return False
    finally:
        conn.close()


def latest_stock_snapshot(
    path: str | Path, symbol: str, *, before_ts: str | None = None
) -> dict[str, Any] | None:
    """Most recent stored snapshot for ``symbol`` (the full payload), or None.

    ``before_ts`` (a stored ``ts_utc``) excludes rows at/after it, so a run can
    diff against the previous report rather than the one it just wrote.
    """
    import json

    try:
        conn = connect(path)
    except Exception:
        return None
    try:
        if before_ts is not None:
            row = conn.execute(
                "SELECT snapshot_json, ts_utc FROM stock_reports WHERE symbol = ? AND ts_utc < ? "
                "ORDER BY ts_utc DESC LIMIT 1", (symbol.upper(), before_ts),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT snapshot_json, ts_utc FROM stock_reports WHERE symbol = ? "
                "ORDER BY ts_utc DESC LIMIT 1", (symbol.upper(),),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["snapshot_json"])
        payload.setdefault("ts_utc", row["ts_utc"])
        return payload
    except Exception:
        return None
    finally:
        conn.close()
