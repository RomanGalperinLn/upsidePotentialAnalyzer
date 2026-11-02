"""Part A — history hygiene: top-2 regression, coalescing, migration, segments.

Offline: an in-memory-ish temp SQLite DB and fabricated runs. The invariants are
the ones the History screenshot violated — no confident number on 2 holdings, one
snapshot per basis per window, distinct bases preserved, and a chart that never
connects across a basis change.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile

import pandas as pd
import pytest

from fund_analyzer import history as H
from fund_analyzer import history_view as hv
from fund_analyzer.core import HoldingsUnavailableError
from fund_analyzer.providers.yahoo import parse_top_holdings, YAHOO_TOP_HOLDINGS_MIN


BASE = dt.datetime(2026, 7, 24, 7, 48, tzinfo=dt.timezone.utc)


def _result(bu, cov, depth="top 10 (as reported by Yahoo top-10)",
            src="Yahoo top-10", full=False):
    return {"fund": "QQQ", "holdings_source": src, "depth_desc": depth,
            "blended_upside": bu, "coverage": cov, "top_n_weight": cov,
            "holdings_full": full, "total_holdings_count": 100,
            "rows_ext": [{"symbol": "NVDA", "weight": 0.5, "upside": bu}]}


@pytest.fixture
def db():
    path = tempfile.mktemp(suffix=".db")
    yield path
    if os.path.exists(path):
        os.unlink(path)


# --- A1: the top-2 depth regression -----------------------------------------


class TestTopTwoRegression:
    def test_degenerate_2_row_frame_rejected_not_analyzed(self):
        df2 = pd.DataFrame({"Holding Percent": [0.076, 0.066]}, index=["NVDA", "AAPL"])
        with pytest.raises(HoldingsUnavailableError, match="too few to analyze"):
            parse_top_holdings(df2, "QQQ")

    def test_healthy_10_row_frame_accepted(self):
        df10 = pd.DataFrame({"Holding Percent": [0.05] * 10},
                            index=[f"S{i}" for i in range(10)])
        assert len(parse_top_holdings(df10, "QQQ")) == 10

    def test_floor_is_configurable_and_boundary_exact(self):
        df = pd.DataFrame({"Holding Percent": [0.1] * 4}, index=list("ABCD"))
        # 4 < 5 default → rejected
        with pytest.raises(HoldingsUnavailableError):
            parse_top_holdings(df, "X")
        # …but accepted if the floor is lowered to 4
        assert len(parse_top_holdings(df, "X", min_rows=4)) == 4

    def test_rejected_frame_is_never_cached(self):
        # Cache poisoning was the cause of the *cluster* of top-2 runs.
        import fund_analyzer.providers.yahoo as ymod
        from fund_analyzer.providers.yahoo import YahooProvider

        class C:
            def __init__(self): self.store = {}
            def get(self, k, ttl): return self.store.get(k)
            def set(self, k, v): self.store[k] = v

        prov = YahooProvider(cache=C(), min_holdings=5)
        df2 = pd.DataFrame({"Holding Percent": [0.5, 0.5]}, index=["A", "B"])
        orig = ymod.with_backoff
        ymod.with_backoff = lambda fn, **k: df2
        try:
            with pytest.raises(HoldingsUnavailableError):
                prov.get_holdings("QQQ")
        finally:
            ymod.with_backoff = orig
        assert prov._cache.store == {}                 # nothing poisoned the cache

    def test_default_floor_value(self):
        assert YAHOO_TOP_HOLDINGS_MIN == 5


# --- A2: coalescing + update-in-window + migration --------------------------


class TestSnapshotHygiene:
    def test_twelve_runs_in_six_minutes_coalesce_to_one(self, db):
        for i in range(12):
            ts = (BASE + dt.timedelta(seconds=30 * i)).isoformat()
            H.record_run(db, _result(0.33 + 0.001 * i, 0.449), ts_utc=ts, min_interval_hours=6.0)
        runs = H.runs_for_fund(db, "QQQ")
        assert len(runs) == 1                          # coalesced (§A2)
        assert runs[-1].blended_upside == pytest.approx(0.341, abs=1e-3)  # latest kept

    def test_distinct_basis_within_window_is_preserved(self, db):
        H.record_run(db, _result(0.33, 0.449), ts_utc=BASE.isoformat(), min_interval_hours=6.0)
        H.record_run(db, _result(0.14, 0.50, depth="top 2 (as reported by Yahoo top-10)"),
                     ts_utc=(BASE + dt.timedelta(minutes=5)).isoformat(), min_interval_hours=6.0)
        runs = H.runs_for_fund(db, "QQQ")
        assert len(runs) == 2                          # distinct basis → not coalesced
        assert {r.depth_desc for r in runs} == {
            "top 10 (as reported by Yahoo top-10)", "top 2 (as reported by Yahoo top-10)"}

    def test_beyond_window_appends(self, db):
        H.record_run(db, _result(0.33, 0.449), ts_utc=BASE.isoformat(), min_interval_hours=6.0)
        H.record_run(db, _result(0.30, 0.449),
                     ts_utc=(BASE + dt.timedelta(hours=7)).isoformat(), min_interval_hours=6.0)
        assert len(H.runs_for_fund(db, "QQQ")) == 2    # outside 6h → new snapshot

    def test_migration_collapses_real_cluster_pattern(self, db):
        # The observed pattern: a dozen same-basis runs banked seconds apart.
        for i in range(12):
            ts = (BASE + dt.timedelta(seconds=20 * i)).isoformat()
            H.record_run(db, _result(0.33, 0.449), ts_utc=ts, min_interval_hours=0.0)  # old append-all
        far = (BASE + dt.timedelta(hours=48)).isoformat()
        H.record_run(db, _result(0.30, 0.449), ts_utc=far, min_interval_hours=0.0)
        before = len(H.runs_for_fund(db, "QQQ"))
        removed = H.coalesce_history(db, 6.0)
        after = H.runs_for_fund(db, "QQQ")
        assert before == 13 and removed == 11 and len(after) == 2   # cluster→1, far→1

    def test_min_interval_zero_preserves_old_append_behavior(self, db):
        for i in range(3):
            H.record_run(db, _result(0.3, 0.4),
                         ts_utc=(BASE + dt.timedelta(seconds=i)).isoformat(), min_interval_hours=0.0)
        assert len(H.runs_for_fund(db, "QQQ")) == 3


# --- A3/A4/A5: segmentation, labels, min-points -----------------------------


def _run(ts, bu, cov, depth, src="Yahoo top-10", full=False):
    return {"ts_utc": ts, "blended_upside": bu, "top_n_weight": cov, "coverage": cov,
            "holdings_full": full, "depth_desc": depth, "holdings_source": src,
            "analyzed_count": hv._analyzed_from_depth(depth), "total_holdings_count": 100}


class TestSegmentation:
    def _mixed(self):
        return [
            _run("2026-07-24T07:48", 0.334, 0.449, "top 10 (as reported by Yahoo top-10)"),
            _run("2026-07-24T07:50", 0.331, 0.449, "top 10 (as reported by Yahoo top-10)"),
            _run("2026-07-25T07:50", 0.140, 0.50, "top 2 (as reported by Yahoo top-10)"),
            _run("2026-07-26T07:50", 0.30, 0.98, "full (as reported by issuer file (ssga))",
                 src="issuer file (ssga)", full=True),
        ]

    def test_mixed_basis_is_segmented_never_one_line(self):
        seg = hv.segment_history(self._mixed(), min_points=3)
        assert seg["n_segments"] == 3                  # top-10, top-2, full
        # the connectable line has exactly the 2 same-basis top-10 points — the
        # cliff to top-2 is a SEPARATE segment, never connected.
        connectable = [s for s in seg["segments"] if s["connectable"]]
        assert len(connectable) == 1 and len(connectable[0]["points"]) == 2
        assert seg["annotations"] and "basis changed" in seg["annotations"][0]["text"]

    def test_basis_labels_are_full_and_show_analyzed_depth(self):
        labels = [s["basis_label"] for s in hv.segment_history(self._mixed())["segments"]]
        assert "Top 10 holdings — Yahoo top-10, 44.9% of fund weight" in labels
        assert "Top 2 holdings — Yahoo top-10, 50.0% of fund weight" in labels
        assert any(l.startswith("Full holdings — issuer file (ssga)") for l in labels)
        # never the fund-total "Top 100" confusion, never a truncated source
        assert not any("Top 100" in l for l in labels)
        assert not any(l.rstrip().endswith("top-") for l in labels)

    def test_min_points_guard(self):
        one = hv.segment_history(self._mixed()[:1], min_points=3)
        assert not one["chartable"] and "insufficient comparable history" in one["reason"]
        enough = hv.segment_history(self._mixed(), min_points=3)
        assert enough["chartable"]

    def test_single_point_segment_is_not_connectable(self):
        seg = hv.segment_history(self._mixed())
        top2 = next(s for s in seg["segments"] if "Top 2" in s["basis_label"])
        assert not top2["connectable"]                 # lone marker, no misleading line
