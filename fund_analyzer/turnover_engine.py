"""Orchestration for turnover & weight-drift (§2, §5).

Pulls stored snapshots from the SQLite history, fetches each interval's total
returns through the market provider, runs the pure decomposition
(:mod:`fund_analyzer.turnover`), and assembles the three-tier block. All network
and DB access lives here; the math stays pure and offline-testable.

The current analysis run is banked by ``analyze_fund`` *before* the report is
built (record_history=True), so the DB's newest snapshot already reflects the
holdings being reported — we simply read the stored series and pair consecutive
comparable snapshots.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from . import history, turnover as tn

log = logging.getLogger(__name__)


def _return_between(series: Any, d0, d1) -> float | None:
    """Total return of a price series between two dates (dividend-adjusted input)."""
    if series is None or d0 is None or d1 is None:
        return None
    try:
        if len(series) < 2:
            return None
        dates = series.index.date
        mask = [(dt >= d0) and (dt <= d1) for dt in dates]
        window = series[mask]
        if len(window) < 2:
            return None
        first, last = float(window.iloc[0]), float(window.iloc[-1])
        if first == 0.0:
            return None
        return last / first - 1.0
    except Exception:  # noqa: BLE001 — a bad series must not break turnover
        log.debug("interval return failed", exc_info=True)
        return None


def _snapshot_from_run(db: Any, run: Any) -> tn.Snapshot:
    """Build a turnover Snapshot from a stored run, EXCLUDING non-equity rows so
    the analyzed set is consistent with how blend/attribution treat cash."""
    holdings: dict[str, float] = {}
    for h in history.run_holdings(db, run.id):
        flags = str(h.get("flags") or "")
        if "non-equity" in flags:
            continue
        sym, w = h.get("symbol"), h.get("weight")
        if sym and w is not None:
            holdings[str(sym)] = float(w)
    return tn.Snapshot(
        as_of=run.holdings_as_of, holdings=holdings,
        full=(None if run.holdings_full is None else bool(run.holdings_full)),
        count=run.total_holdings_count, ts_utc=run.ts_utc)


def compute_turnover_block(
    fund: str,
    *,
    db: Any,
    market: Any,
    reported_ratio: float | None = None,
    reported_as_of: str | None = None,
    config: Any = None,
    returns_between: Callable[[Any, Any, Any], float | None] | None = None,
) -> tn.TurnoverBlock:
    """Assemble the turnover block for ``fund`` from stored history (§2, §5).

    ``returns_between(series, d0, d1)`` is injectable for tests; by default it
    slices the market provider's total-return series.
    """
    min_days = int(getattr(config, "turnover_min_interval_days", 20)) if config else 20
    annualize = bool(getattr(config, "turnover_annualize", True)) if config else True
    top_moves = int(getattr(config, "turnover_top_moves", 10)) if config else 10
    require_same_depth = bool(getattr(config, "turnover_require_same_depth", True)) if config else True
    implausible_max = float(getattr(config, "turnover_implausible_max", tn.TURNOVER_IMPLAUSIBLE_MAX)) \
        if config else tn.TURNOVER_IMPLAUSIBLE_MAX
    ret_fn = returns_between or _return_between

    runs = history.runs_for_fund(db, fund) if db is not None else []
    snapshots = [_snapshot_from_run(db, r) for r in runs]
    snapshots = [s for s in snapshots if s.holdings]           # drop empty snapshots

    intervals: list[tn.IntervalTurnover] = []
    price_cache: dict[str, Any] = {}

    def _series(sym: str):
        if sym not in price_cache:
            try:
                price_cache[sym] = (market.get_price_history(sym) or {}).get("total_return")
            except Exception:  # noqa: BLE001
                price_cache[sym] = None
        return price_cache[sym]

    for start, end in zip(snapshots, snapshots[1:]):
        d0, d1 = tn._parse_day(start.endpoint()), tn._parse_day(end.endpoint())
        interval_returns: dict[str, float | None] = {}
        for sym in set(start.holdings) | set(end.holdings):
            interval_returns[sym] = ret_fn(_series(sym), d0, d1)
        intervals.append(tn.compute_interval_turnover(
            start, end, interval_returns, min_interval_days=min_days, annualize=annualize,
            top_moves=top_moves, require_same_depth=require_same_depth))

    return tn.assemble_turnover_block(
        reported_ratio=reported_ratio, reported_as_of=reported_as_of,
        intervals=intervals, n_snapshots=len(snapshots), min_interval_days=min_days,
        implausible_max=implausible_max)


def weight_history_series(
    fund: str, *, db: Any, top_n: int = 8, max_snapshots: int = 12
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the stacked-weight-history input: the last ``max_snapshots``
    snapshots and the ``top_n`` symbols by latest weight (§4c)."""
    runs = history.runs_for_fund(db, fund) if db is not None else []
    snaps = [_snapshot_from_run(db, r) for r in runs if r]
    snaps = [s for s in snaps if s.holdings][-max_snapshots:]
    if not snaps:
        return [], []
    latest = snaps[-1].holdings
    top = [s for s, _ in sorted(latest.items(), key=lambda kv: -kv[1])[:top_n]]
    series = [{"as_of": s.endpoint(), "weights": dict(s.holdings)} for s in snaps]
    return series, top
