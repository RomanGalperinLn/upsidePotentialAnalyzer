"""Phase 3 tests (§13.4) — checklist status logic, snapshots, change tracking.

Covers: exactly-at-threshold semantics (defined per comparator), config-modified
thresholds honored + displayed, snapshot round-trip through SQLite, delta math
($ and % target change, percentile drift, consensus shift, flipped statuses),
the no-prior state, and the v3 → v4 migration preserving existing rows.
"""

from __future__ import annotations

import pytest

from fund_analyzer import history
from fund_analyzer import stock_checklist as sc
from fund_analyzer import stock_report as sr
from fund_analyzer.report.narrative import check_compliance


def _data(*, own=None, n_analysts=6, dispersion=0.20, price=200.0, sma200=170.0,
          eps=5.0, composite=0.3, percentile=70.0, target=250.0, upside=0.25,
          grades=None) -> sr.StockReportData:
    components = [
        {"key": "momentum", "score": None, "available": True,
         "raw": {"price": price, "price_avg_200": sma200}, "note": ""},
        {"key": "analyst", "score": 0.4, "available": True,
         "raw": dict(grades or {"strong_buy": 10, "buy": 5, "hold": 3, "sell": 1, "strong_sell": 0}),
         "note": ""},
    ]
    return sr.StockReportData(
        symbol="NVDA", as_of="2024-06-30", price=price, target=target, upside=upside,
        n_analysts=n_analysts, dispersion=dispersion, composite=composite, percentile=percentile,
        own_metrics=own if own is not None else
        {"roe": 0.40, "debt_equity": 0.20, "revenue_growth": 0.30, "net_margin": 0.45},
        components=components,
        earnings={"history": [{"date": "2023-09-30", "eps": eps}]} if eps is not None else None,
    )


# --- §13.4 checklist status logic at boundaries ------------------------------


def test_min_thresholds_inclusive_at_boundary():
    ch = sc.evaluate_checklist(_data(n_analysts=5, own={"roe": 0.10}),
                               {"min_analysts": 5, "min_roe": 0.10})
    status = ch.status_map()
    assert status["analysts"] == "met"        # ≥ : exactly 5 → met
    assert status["roe"] == "met"             # ≥ : exactly at 0.10 → met


def test_min_thresholds_just_below_boundary():
    ch = sc.evaluate_checklist(_data(n_analysts=4, own={"roe": 0.0999}),
                               {"min_analysts": 5, "min_roe": 0.10})
    status = ch.status_map()
    assert status["analysts"] == "not_met"
    assert status["roe"] == "not_met"


def test_max_thresholds_inclusive_at_boundary():
    ch = sc.evaluate_checklist(_data(own={"debt_equity": 1.0}, dispersion=0.30),
                               {"max_debt_equity": 1.0, "max_dispersion": 0.30})
    status = ch.status_map()
    assert status["debt_equity"] == "met"     # ≤ : exactly 1.0 → met
    assert status["dispersion"] == "met"      # ≤ : exactly 0.30 → met


def test_strict_positive_checks_at_zero_are_not_met():
    ch = sc.evaluate_checklist(_data(eps=0.0, own={"revenue_growth": 0.0}),
                               {"min_eps": 0.0, "min_revenue_growth": 0.0})
    status = ch.status_map()
    assert status["eps_positive"] == "not_met"    # > : exactly 0 → not met
    assert status["revenue_growth"] == "not_met"


def test_price_vs_200dma_boundary_strict():
    at = sc.evaluate_checklist(_data(price=170.0, sma200=170.0)).status_map()
    above = sc.evaluate_checklist(_data(price=170.01, sma200=170.0)).status_map()
    assert at["price_200dma"] == "not_met"        # equal → not above
    assert above["price_200dma"] == "met"


def test_missing_value_is_na_not_imputed():
    ch = sc.evaluate_checklist(_data(own={"roe": 0.4}, eps=None))  # no earnings
    status = ch.status_map()
    assert status["eps_positive"] == "n/a"
    assert status["debt_equity"] == "n/a"         # own_metrics lacks debt_equity


def test_config_thresholds_honored_and_displayed():
    ch = sc.evaluate_checklist(_data(n_analysts=6), {"min_analysts": 8})
    crit = next(c for c in ch.criteria if c.key == "analysts")
    assert crit.threshold == 8 and crit.threshold_str == "8"
    assert crit.status == "not_met"               # 6 < 8
    assert crit.comparator == ">="


def test_checklist_header_is_descriptive_not_advice():
    ch = sc.evaluate_checklist(_data())
    # the header is fixed boilerplate that *negates* advice (like DISCLAIMER):
    # it deliberately contains "recommendation", so it is exempt from the
    # generated-text banned-phrase gate and stripped in the Phase-6 doc check.
    assert "not a scoring system, rating, or recommendation" in ch.header
    # the generated criterion labels, by contrast, must be banned-phrase-clean
    blob = " ".join(c.label for c in ch.criteria)
    assert check_compliance(blob) == []


# --- §13.4 snapshot + change tracking (pure) ---------------------------------


def test_no_prior_state():
    ch = sc.evaluate_checklist(_data())
    cur = sc.snapshot_from_data(_data(), ch)
    report = sc.build_change_report(cur, None)
    assert report.has_prior is False
    assert report.note == sc.NO_PRIOR_NOTE
    assert report.changes == []


def test_target_delta_dollar_and_percent():
    ch = sc.evaluate_checklist(_data())
    prior = sc.snapshot_from_data(_data(target=210.0), ch)
    prior["as_of"] = "2024-03-31"
    cur = sc.snapshot_from_data(_data(target=228.0), ch)
    report = sc.build_change_report(cur, prior)
    tgt = next(c for c in report.changes if c.key == "target")
    # Prices carry two decimals everywhere (format.price, §2.4): the old
    # magnitude-dependent form rendered "$96.09" and "$151" in the same row.
    assert "$210.00 → $228.00" in tgt.text
    assert "+8.6%" in tgt.text and "2024-03-31" in tgt.text
    assert tgt.delta == pytest.approx(18.0)


def test_percentile_drift_and_flipped_status_detected():
    prior_data = _data(percentile=62.0, own={"roe": 0.05})   # roe below 0.10 → not met
    cur_data = _data(percentile=78.0, own={"roe": 0.40})     # roe above → met
    prior = sc.snapshot_from_data(prior_data, sc.evaluate_checklist(prior_data))
    cur_ch = sc.evaluate_checklist(cur_data)
    cur = sc.snapshot_from_data(cur_data, cur_ch)
    report = sc.build_change_report(cur, prior, labels=cur_ch.label_map())
    keys = {c.key for c in report.changes}
    assert "percentile" in keys
    drift = next(c for c in report.changes if c.key == "percentile")
    assert "62nd → 78th" in drift.text and "+16 points" in drift.text
    flip = next(c for c in report.changes if c.key == "checklist_roe")
    assert "changed from not met to met" in flip.text


def test_consensus_mix_shift_detected():
    ch = sc.evaluate_checklist(_data())
    prior = sc.snapshot_from_data(
        _data(grades={"strong_buy": 5, "buy": 10, "hold": 8, "sell": 2, "strong_sell": 0}), ch)
    cur = sc.snapshot_from_data(
        _data(grades={"strong_buy": 12, "buy": 13, "hold": 3, "sell": 1, "strong_sell": 0}), ch)
    report = sc.build_change_report(cur, prior)
    mix = next(c for c in report.changes if c.key == "consensus")
    assert "buys 15 → 25" in mix.text and "holds 8 → 3" in mix.text


def test_change_report_text_is_banned_phrase_clean():
    prior_data = _data(target=210.0, price=180.0, percentile=62.0, own={"roe": 0.05})
    cur_data = _data(target=228.0, price=200.0, percentile=78.0, own={"roe": 0.40})
    cur_ch = sc.evaluate_checklist(cur_data)
    prior = sc.snapshot_from_data(prior_data, sc.evaluate_checklist(prior_data))
    prior["as_of"] = "2024-03-31"
    cur = sc.snapshot_from_data(cur_data, cur_ch)
    report = sc.build_change_report(cur, prior, labels=cur_ch.label_map())
    assert report.changes
    for c in report.changes:
        assert check_compliance(c.text) == []


# --- §13.4 persistence round-trip + migration --------------------------------


def test_snapshot_round_trip_and_second_run_reads_deltas(tmp_path):
    db = tmp_path / "history.db"
    prior_data = _data(target=210.0, percentile=62.0)
    prior_snap = sc.snapshot_from_data(prior_data, sc.evaluate_checklist(prior_data))
    assert history.record_stock_snapshot(db, prior_snap) is True

    loaded = history.latest_stock_snapshot(db, "NVDA")     # the "second run" read
    assert loaded is not None
    for key in ("symbol", "target", "percentile", "checklist", "grades"):
        assert loaded[key] == prior_snap[key]

    cur_data = _data(target=228.0, percentile=78.0)
    cur_ch = sc.evaluate_checklist(cur_data)
    cur_snap = sc.snapshot_from_data(cur_data, cur_ch)
    report = sc.build_change_report(cur_snap, loaded, labels=cur_ch.label_map())
    assert report.has_prior is True
    assert any(c.key == "target" for c in report.changes)


def test_latest_snapshot_none_on_empty_db(tmp_path):
    assert history.latest_stock_snapshot(tmp_path / "history.db", "NVDA") is None


def test_migration_v3_to_v4_preserves_rows(monkeypatch, tmp_path):
    db = tmp_path / "history.db"
    # Build the DB at the *previous* schema version and add a row.
    monkeypatch.setattr(history, "SCHEMA_VERSION", 3)
    history.save_portfolio(db, "P", [{"symbol": "AAPL", "weight": 1.0}])
    conn = history.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "stock_reports" not in tables
    conn.close()

    # Now migrate forward to v4.
    monkeypatch.setattr(history, "SCHEMA_VERSION", 4)
    conn = history.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "stock_reports" in tables
    conn.close()
    assert history.list_portfolios(db) == ["P"]      # pre-existing row preserved
