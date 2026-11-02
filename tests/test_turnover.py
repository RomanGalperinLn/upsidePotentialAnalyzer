"""Phase 2 tests (§9.1, §9.6) — the active/passive weight decomposition.

The correctness ANCHOR (§9.1): prices move, the manager does nothing → active
turnover ≈ 0 and passive drift > 0. If this fails, the feature is measuring the
wrong thing (a volatile fund would read as a churning one).
"""

from __future__ import annotations

import math

import pytest

from fund_analyzer import turnover as tn


def _approx(a, b, tol=1e-9):
    return abs(a - b) <= tol


# --- §9.1 the decomposition (critical) ---------------------------------------


def test_prices_move_manager_idle_gives_zero_active_turnover():
    """THE anchor. Manager does nothing; prices move → active≈0, passive>0."""
    prior = {"A": 0.50, "B": 0.30, "C": 0.20}
    returns = {"A": 1.00, "B": 0.00, "C": -0.50}       # A doubles, C halves
    # "manager idle" ⇒ actual current weights ARE the no-trade counterfactual
    current = tn.no_trade_weights(prior, returns)
    d = tn.decompose_weights(prior, current, returns)
    assert d.active_turnover is not None
    assert _approx(d.active_turnover, 0.0), f"active turnover should be ~0, got {d.active_turnover}"
    assert d.passive_drift > 0.0                        # the market DID reshuffle weights
    assert all(_approx(v, 0.0) for v in d.active.values())


def test_prices_flat_manager_rebalances_equals_hand_computed():
    """Inverse: flat prices, manager rebalances → active = ½Σ|Δw|, passive ≈ 0."""
    prior = {"A": 0.50, "B": 0.30, "C": 0.20}
    current = {"A": 0.20, "B": 0.30, "C": 0.50}         # swapped A and C
    returns = {"A": 0.0, "B": 0.0, "C": 0.0}
    d = tn.decompose_weights(prior, current, returns)
    hand = 0.5 * (abs(0.20 - 0.50) + abs(0.30 - 0.30) + abs(0.50 - 0.20))
    assert _approx(d.active_turnover, hand)             # 0.30
    assert _approx(d.passive_drift, 0.0)
    assert d.reconciles()


def test_mixed_components_reconcile_per_symbol():
    """Both components non-zero; active_i + passive_i == current_i − prior_i."""
    prior = {"A": 0.50, "B": 0.30, "C": 0.20}
    current = {"A": 0.35, "B": 0.40, "C": 0.25}
    returns = {"A": 0.20, "B": -0.10, "C": 0.05}
    d = tn.decompose_weights(prior, current, returns)
    assert d.reconciles()
    # spot-check one symbol by hand: no_trade renormalizes grown weights to Σprior=1.0
    grown = {"A": 0.5 * 1.2, "B": 0.3 * 0.9, "C": 0.2 * 1.05}
    g = sum(grown.values())
    nt_A = grown["A"] / g * 1.0
    assert _approx(d.no_trade["A"], nt_A)
    assert _approx(d.active["A"], 0.35 - nt_A)
    assert _approx(d.passive_shift["A"], nt_A - 0.50)


def test_no_trade_counterfactual_preserves_prior_total():
    prior = {"A": 0.45, "B": 0.25, "C": 0.10}          # sums to 0.80 (top-N slice)
    returns = {"A": 0.3, "B": -0.1, "C": 0.5}
    nt = tn.no_trade_weights(prior, returns)
    assert _approx(sum(nt.values()), 0.80)             # renormalized to the prior total, not 1.0


# --- §9.2 entries / exits ----------------------------------------------------


def test_full_replacement_is_100pct_turnover():
    prior = {"A": 0.5, "B": 0.5}
    current = {"C": 0.5, "D": 0.5}
    returns = {"A": 0.0, "B": 0.0}                      # entries need no return
    d = tn.decompose_weights(prior, current, returns)
    # sells A,B (0.5+0.5) and buys C,D (0.5+0.5) → ½·2.0 = 1.0
    assert _approx(d.active_turnover, 1.0)


def test_identical_snapshots_zero_turnover():
    prior = {"A": 0.5, "B": 0.3, "C": 0.2}
    d = tn.decompose_weights(prior, dict(prior), {"A": 0.0, "B": 0.0, "C": 0.0})
    assert _approx(d.active_turnover, 0.0)
    assert _approx(d.passive_drift, 0.0)


def test_entry_is_pure_active_needs_no_return():
    prior = {"A": 0.6, "B": 0.4}
    current = {"A": 0.5, "B": 0.3, "NEW": 0.2}
    returns = {"A": 0.0, "B": 0.0}                      # NEW has no return; it's an entry
    d = tn.decompose_weights(prior, current, returns)
    assert d.no_trade.get("NEW", 0.0) == 0.0
    assert _approx(d.active["NEW"], 0.2)               # pure active
    assert "NEW" not in d.unattributable               # entries are never unattributable


# --- §9.6 unattributable bucket ----------------------------------------------


def test_prior_holding_without_return_is_unattributable_not_active():
    prior = {"A": 0.5, "B": 0.3, "GHOST": 0.2}
    current = {"A": 0.6, "B": 0.4}
    returns = {"A": 0.0, "B": 0.0}                      # GHOST has no interval price data
    d = tn.decompose_weights(prior, current, returns)
    assert "GHOST" in d.unattributable
    assert _approx(d.unattributable_weight, 0.2)
    assert "GHOST" not in d.active                      # NOT counted as a sell
    # counterfactual + turnover computed only over A, B
    assert set(d.no_trade) == {"A", "B"}


def test_negative_weights_flagged_but_pass_through():
    prior = {"A": 0.7, "SHORT": -0.1}
    current = {"A": 0.8, "SHORT": -0.2}
    returns = {"A": 0.0, "SHORT": 0.0}
    d = tn.decompose_weights(prior, current, returns)
    assert "SHORT" in d.flagged_negative
    assert d.active_turnover is not None                # arithmetic still runs


def test_empty_prior_degrades_cleanly():
    d = tn.decompose_weights({}, {"A": 1.0}, {})
    assert d.passive_drift is None                      # no counterfactual possible
    assert _approx(d.active_turnover or 0.0, 0.5)       # A is a pure entry


def test_to_dict_serializable():
    d = tn.decompose_weights({"A": 1.0}, {"A": 0.5, "B": 0.5}, {"A": 0.0})
    out = d.to_dict()
    for k in ("active_turnover", "passive_drift", "unattributable_weight", "active"):
        assert k in out


# --- §9.5 Tier 1 read + Tier 3 states ----------------------------------------

def test_reported_turnover_read_forms():
    assert tn.reported_turnover_read(None) == "not reported"        # never 0
    assert "entire portfolio once per year" in tn.reported_turnover_read(1.0)
    assert "100%" in tn.reported_turnover_read(1.0)
    assert "about 25% of the portfolio" in tn.reported_turnover_read(0.25)
    assert "about 2.0 times" in tn.reported_turnover_read(2.0)
    assert "no reported trading" in tn.reported_turnover_read(0.0)


def test_insufficient_history_state_mentions_min_interval():
    s0 = tn.insufficient_history_state(20, 0)
    assert "two runs at least 20 days apart" in s0
    assert "populates as you analyze" in s0
    assert "one run on record" in tn.insufficient_history_state(20, 1)


def test_reported_read_is_banned_phrase_clean():
    from fund_analyzer.report.narrative import check_compliance
    for r in (None, 0.0, 0.25, 1.0, 2.5):
        assert check_compliance(tn.reported_turnover_read(r)) == []
    assert check_compliance(tn.insufficient_history_state(20, 1)) == []


# --- Phase 4: per-interval metrics -------------------------------------------

def _snap(as_of, holdings, full=True, count=None):
    return tn.Snapshot(as_of=as_of, holdings=holdings, full=full,
                       count=count if count is not None else len(holdings))


def test_annualization_labeled_and_scaled():
    """§9.3: a 30-day interval scales by 365/30 and carries its label."""
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.5})
    end = _snap("2026-01-31", {"A": 0.2, "B": 0.8})     # 30 days; flat prices
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0},
                                      min_interval_days=20, annualize=True)
    assert not it.skipped
    assert _approx(it.active_turnover, 0.3)              # ½·(0.3+0.3)
    assert it.annualized and _approx(it.active_turnover_annualized, 0.3 * 365.0 / 30.0)
    assert "30 days" in it.interval_label and "2026-01-01" in it.interval_label


def test_sub_minimum_interval_skipped_with_reason():
    """§9.3: below the minimum → skipped, reason given, no fabricated number."""
    start = _snap("2026-01-01", {"A": 1.0})
    end = _snap("2026-01-10", {"A": 0.5, "B": 0.5})     # 9 days
    it = tn.compute_interval_turnover(start, end, {"A": 0.0}, min_interval_days=20)
    assert it.skipped and "below the 20-day minimum" in it.skip_reason
    assert it.active_turnover is None


def test_uses_holdings_as_of_not_run_timestamp():
    start = tn.Snapshot(as_of="2026-01-01", holdings={"A": 1.0}, full=True,
                        ts_utc="2026-06-01T00:00:00Z")   # ts_utc very different
    end = tn.Snapshot(as_of="2026-03-02", holdings={"A": 0.5, "B": 0.5}, full=True,
                      ts_utc="2026-06-15T00:00:00Z")
    it = tn.compute_interval_turnover(start, end, {"A": 0.0}, min_interval_days=20)
    assert it.days == 60                                 # Jan 1 → Mar 2, not the ts_utc gap


def test_depth_mismatch_skipped_when_required():
    """§9.4: top-10 vs full → skipped with reason when require_same_depth."""
    start = _snap("2026-01-01", {c: 0.1 for c in "ABCDEFGHIJ"}, full=False, count=10)
    end = _snap("2026-03-01", {c: 0.1 for c in "ABCDEFGHIJ"} | {"K": 0.05}, full=True, count=100)
    it = tn.compute_interval_turnover(start, end, {c: 0.0 for c in "ABCDEFGHIJ"},
                                      require_same_depth=True)
    assert it.skipped and "depth mismatch" in it.skip_reason


def test_depth_mismatch_alone_produces_no_phantom_turnover():
    """§9.4 (the explicit test): a depth change with unchanged real weights →
    restricted to the overlap, entries/exits suppressed, ~0 turnover."""
    common = {c: 0.1 for c in "ABCDEFGHIJ"}
    start = _snap("2026-01-01", dict(common), full=False, count=10)
    end = _snap("2026-03-01", dict(common) | {"K": 0.02, "L": 0.03}, full=True, count=100)
    it = tn.compute_interval_turnover(start, end, {c: 0.0 for c in common},
                                      require_same_depth=False)
    assert not it.skipped
    assert _approx(it.active_turnover, 0.0)             # NO phantom turnover
    assert it.entries == [] and it.exits == []         # suppressed
    assert "restricted to 10 overlapping" in it.depth_note


def test_entries_exits_counted_with_weights():
    """§9.2: entries/exits with names + weights."""
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    end = _snap("2026-03-01", {"A": 0.5, "B": 0.3, "D": 0.2})   # C exits, D enters
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0, "C": 0.0})
    assert [e["symbol"] for e in it.entries] == ["D"] and _approx(it.entry_weight, 0.2)
    assert [e["symbol"] for e in it.exits] == ["C"] and _approx(it.exit_weight, 0.2)


def test_stability_concentration_count_deltas():
    """§9.7: stability, HHI/effN deltas, count change."""
    start = _snap("2026-01-01", {"A": 0.4, "B": 0.4, "C": 0.2}, count=3)
    end = _snap("2026-03-01", {"A": 0.5, "B": 0.5}, count=2)     # C dropped, concentrated
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0, "C": 0.0})
    # stability: prior weight in still-held names = (0.4+0.4)/1.0 = 0.8
    assert _approx(it.stability, 0.8)
    assert it.holdings_count_change == -1
    assert it.hhi_end > it.hhi_start and it.hhi_change > 0        # more concentrated
    assert it.effn_change < 0                                     # fewer effective names


def test_top_moves_ordered_by_active_change():
    start = _snap("2026-01-01", {"A": 0.4, "B": 0.3, "C": 0.3})
    end = _snap("2026-03-01", {"A": 0.1, "B": 0.6, "C": 0.3})    # B up, A down
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0, "C": 0.0}, top_moves=2)
    assert it.top_increases[0]["symbol"] == "B"
    assert it.top_decreases[0]["symbol"] == "A"


def test_interval_to_dict_and_compliance():
    from fund_analyzer.report.narrative import check_compliance
    start = _snap("2026-01-01", {"A": 1.0})
    end = _snap("2026-03-01", {"A": 0.5, "B": 0.5})
    it = tn.compute_interval_turnover(start, end, {"A": 0.0})
    d = it.to_dict()
    assert "active_turnover_annualized" in d and "interval_label" in d
    assert check_compliance(it.depth_note + " " + (it.skip_reason or "")) == []


# --- §9.5 tier assembly + conclusion -----------------------------------------

def test_tier2_assembly_with_conclusion():
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    end = _snap("2026-03-02", {"A": 0.4, "B": 0.3, "D": 0.3})   # C exit, D entry; 60d
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0, "C": 0.0})
    block = tn.assemble_turnover_block(reported_ratio=0.35, reported_as_of="2025-12-31",
                                       intervals=[it], n_snapshots=2, min_interval_days=20)
    assert block.tier == tn.TIER_SNAPSHOT
    assert block.conclusion and "changed beyond price movement" in block.conclusion
    assert "1 new position" in block.conclusion and "1 exit" in block.conclusion
    assert "Reported turnover: 35%" in block.dashboard_line
    assert "annualized" in block.dashboard_line


def test_tier3_when_no_usable_intervals():
    """Zero or one snapshot, or all skipped → Tier 3 state, Tier 1 still shown."""
    block = tn.assemble_turnover_block(reported_ratio=None, reported_as_of=None,
                                       intervals=[], n_snapshots=1, min_interval_days=20)
    assert block.tier == tn.TIER_INSUFFICIENT
    assert block.conclusion is None
    assert "populates as you analyze" in block.insufficient_state
    assert block.reported_read == "not reported"       # never 0
    assert "not reported" in block.dashboard_line


def test_tier3_when_only_skipped_intervals():
    skipped = tn.compute_interval_turnover(
        _snap("2026-01-01", {"A": 1.0}), _snap("2026-01-05", {"A": 0.5, "B": 0.5}),
        {"A": 0.0}, min_interval_days=20)      # 4 days → skipped
    block = tn.assemble_turnover_block(reported_ratio=0.5, reported_as_of="2025-12-31",
                                       intervals=[skipped], n_snapshots=2, min_interval_days=20)
    assert block.tier == tn.TIER_INSUFFICIENT
    assert block.latest is None


def test_block_text_is_banned_phrase_clean():
    from fund_analyzer.report.narrative import check_compliance
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.5})
    end = _snap("2026-03-02", {"A": 0.7, "C": 0.3})
    it = tn.compute_interval_turnover(start, end, {"A": 0.0, "B": 0.0})
    block = tn.assemble_turnover_block(reported_ratio=1.2, reported_as_of="2025-12-31",
                                       intervals=[it], n_snapshots=2, min_interval_days=20)
    blob = " ".join(filter(None, [block.conclusion, block.methodology, block.dashboard_line,
                                  block.reported_read]))
    assert check_compliance(blob) == []


def test_determinism_same_inputs_same_block():
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    end = _snap("2026-03-02", {"A": 0.4, "B": 0.3, "D": 0.3})
    def build():
        it = tn.compute_interval_turnover(start, end, {"A": 0.1, "B": -0.1, "C": 0.0})
        return tn.assemble_turnover_block(reported_ratio=0.35, reported_as_of="x",
                                          intervals=[it], n_snapshots=2, min_interval_days=20).to_dict()
    assert build() == build()


# --- Phase 5: charts render (base64, placeholders on missing data) -----------

def _interval_dict():
    start = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    end = _snap("2026-03-02", {"A": 0.4, "B": 0.3, "D": 0.3})
    return tn.compute_interval_turnover(start, end, {"A": 0.1, "B": -0.05, "C": 0.0}).to_dict()


def test_charts_render_base64_and_placeholders():
    from fund_analyzer.report import charts as ch
    it = _interval_dict()
    assert len(ch.chart_turnover_over_time([it])) > 100
    assert len(ch.chart_weight_change_tornado(it)) > 100
    # missing-data → labeled placeholder, never empty/broken
    assert len(ch.chart_turnover_over_time([])) > 100
    assert len(ch.chart_weight_change_tornado({"skipped": True})) > 100
    assert len(ch.chart_weight_history([], [])) > 100                 # <3 snapshots
    series = [{"as_of": f"2026-0{i}-01", "weights": {"A": 0.5, "B": 0.3}} for i in (1, 2, 3)]
    assert len(ch.chart_weight_history(series, ["A", "B"])) > 100


def test_charts_deterministic():
    from fund_analyzer.report import charts as ch
    it = _interval_dict()
    assert ch.chart_turnover_over_time([it]) == ch.chart_turnover_over_time([it])
    assert ch.chart_weight_change_tornado(it) == ch.chart_weight_change_tornado(it)


# --- Phase 6a: orchestration + report wiring ---------------------------------

def test_orchestration_excludes_non_equity_and_computes_tier2(tmp_path):
    import pandas as pd
    from fund_analyzer import history, turnover_engine as te

    db = tmp_path / "h.db"
    history.record_run(db, {"fund": "TFND", "holdings_as_of": "2026-01-01", "holdings_full": True,
        "total_holdings_count": 4, "rows_ext": [
        {"symbol": "A", "weight": 0.40, "flags": []}, {"symbol": "B", "weight": 0.30, "flags": []},
        {"symbol": "C", "weight": 0.20, "flags": []}, {"symbol": "CASH", "weight": 0.10, "flags": ["non-equity"]}]},
        ts_utc="2026-01-01T00:00:00Z")
    history.record_run(db, {"fund": "TFND", "holdings_as_of": "2026-03-02", "holdings_full": True,
        "total_holdings_count": 4, "rows_ext": [
        {"symbol": "A", "weight": 0.30, "flags": []}, {"symbol": "B", "weight": 0.35, "flags": []},
        {"symbol": "D", "weight": 0.25, "flags": []}, {"symbol": "CASH", "weight": 0.10, "flags": ["non-equity"]}]},
        ts_utc="2026-03-02T00:00:00Z")

    class FlatMarket:
        def get_price_history(self, sym):
            idx = pd.date_range("2025-12-01", "2026-04-01", freq="D")
            return {"total_return": pd.Series(100.0, index=idx)}

    block = te.compute_turnover_block("TFND", db=db, market=FlatMarket(),
                                      reported_ratio=0.35, reported_as_of="2025-12-31")
    lt = block.latest
    assert block.tier == tn.TIER_SNAPSHOT
    # flat prices → all active; ½·(|−.1|+|.05|+.2 exit+.25 entry) = 0.30
    assert _approx(lt.active_turnover, 0.30)
    assert _approx(lt.active_turnover_annualized, 0.30 * 365.0 / 60.0)
    assert [e["symbol"] for e in lt.entries] == ["D"]
    assert [e["symbol"] for e in lt.exits] == ["C"]
    assert "CASH" not in lt.top_increases + lt.top_decreases + \
           [e["symbol"] for e in lt.entries]        # non-equity excluded
    assert _approx(lt.stability, 0.70 / 0.90)


def test_report_builder_renders_turnover_section():
    import importlib.util
    spec = importlib.util.spec_from_file_location("trb", "tests/test_report_builder.py")
    trb = importlib.util.module_from_spec(spec); spec.loader.exec_module(trb)
    from fund_analyzer.report import builder

    bundle = trb._bundle()
    s0 = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    s1 = _snap("2026-03-02", {"A": 0.4, "B": 0.3, "D": 0.3})
    it = tn.compute_interval_turnover(s0, s1, {"A": 0.1, "B": -0.05, "C": 0.0})
    blk = tn.assemble_turnover_block(reported_ratio=0.35, reported_as_of="2025-12-31",
                                     intervals=[it], n_snapshots=2, min_interval_days=20).to_dict()
    blk["weight_history"] = {"series": [], "top": []}
    bundle["turnover"] = blk
    data = builder.compute_report(bundle)
    html = builder.render_html(data)
    assert "Holdings changes &amp; turnover" in html
    assert "Turnover — Reported turnover" in html            # dashboard line
    assert any(s.metric == "turnover" for s in data["conclusion"])
    assert data["charts"].get("turnover_time") and data["charts"].get("turnover_tornado")


def test_report_tier3_state_when_no_history():
    import importlib.util
    spec = importlib.util.spec_from_file_location("trb", "tests/test_report_builder.py")
    trb = importlib.util.module_from_spec(spec); spec.loader.exec_module(trb)
    from fund_analyzer.report import builder
    bundle = trb._bundle()
    blk = tn.assemble_turnover_block(reported_ratio=None, reported_as_of=None,
                                     intervals=[], n_snapshots=1, min_interval_days=20).to_dict()
    blk["weight_history"] = {"series": [], "top": []}
    bundle["turnover"] = blk
    html = builder.render_html(builder.compute_report(bundle))
    assert "populates as you analyze" in html
    assert "not reported" in html


# --- Phase 6b: CLI + glossary ------------------------------------------------

def test_glossary_has_turnover_terms_and_clean():
    from fund_analyzer import glossary as gl
    from fund_analyzer.report.narrative import check_compliance
    for key in ("turnover", "weight_drift", "active_change", "passive_drift"):
        assert key in gl.GLOSSARY
        assert check_compliance(gl.GLOSSARY[key].definition) == []
    # the cost fact lives in the glossary, stated neutrally
    assert "trading costs" in gl.GLOSSARY["turnover"].definition


def test_cli_prints_tier2(capsys):
    from fund_analyzer import __main__ as m
    s0 = _snap("2026-01-01", {"A": 0.5, "B": 0.3, "C": 0.2})
    s1 = _snap("2026-03-02", {"A": 0.4, "B": 0.3, "D": 0.3})
    it = tn.compute_interval_turnover(s0, s1, {"A": 0.1, "B": -0.05, "C": 0.0})
    blk = tn.assemble_turnover_block(reported_ratio=0.35, reported_as_of="2025-12-31",
                                     intervals=[it], n_snapshots=2, min_interval_days=20).to_dict()
    m._print_turnover({"fund": "TFND", "fund_name": "Test", "turnover": blk})
    txt = capsys.readouterr().out
    assert "Reported turnover: 35%" in txt
    assert "Active turnover (annualized)" in txt and "Passive drift" in txt
    assert "changed beyond price movement" in txt


def test_cli_dispatch_monkeypatched(monkeypatch, capsys):
    from fund_analyzer import __main__ as m
    from fund_analyzer import engine
    blk = tn.assemble_turnover_block(reported_ratio=None, reported_as_of=None,
                                     intervals=[], n_snapshots=1, min_interval_days=20).to_dict()
    monkeypatch.setattr(engine, "compute_fund_turnover",
                        lambda fund, **kw: {"fund": "QQQ", "fund_name": "Q", "turnover": blk})
    rc = m._turnover_main(["QQQ"])
    assert rc == 0
    assert "populates as you analyze" in capsys.readouterr().out


# --- reported-turnover UNITS bug + implausibility guard (§6) ------------------

import pytest as _pytest


class TestReportedTurnoverUnits:
    @_pytest.mark.parametrize("raw,expected_pct", [
        (0.4897, 48.97),          # fraction → 48.97%
        (48.97, 48.97),           # already-percent → recovered → 48.97% (NOT 4897%)
        ("48.97%", 48.97),        # string with %
        ("0.4897", 48.97),        # bare-number string (fraction)
        (0.29, 29.0),             # FCNTX
        (4.97, 497.0),            # PTTRX 497% — legit high fraction, untouched
        (6.74, 674.0),            # PIMIX 674% — legit, untouched
    ])
    def test_normalization_table(self, raw, expected_pct):
        r = tn.interpret_reported_turnover(raw)
        assert r.ratio is not None
        assert r.ratio * 100 == _pytest.approx(expected_pct, abs=0.01)

    @_pytest.mark.parametrize("raw", [None, "", "n/a", -0.3, "-5%", 0.0, "0", "0%"])
    def test_missing_or_invalid_is_not_reported_never_zero(self, raw):
        # A bare 0.0 is the provider's missing-value default, not a real datum
        # (§D9): no fund truly has zero turnover, so it reads "not reported" and
        # the plain-language "no reported trading" sentence must not render.
        r = tn.interpret_reported_turnover(raw)
        assert r.ratio is None and r.read == tn.NOT_REPORTED and not r.suspect
        assert "no reported trading" not in r.read

    def test_the_4897_regression(self):
        """The exact reported bug: raw 48.97 must render ~49%, NEVER 4897%."""
        blk = tn.assemble_turnover_block(reported_ratio=48.97, reported_as_of="2024-12-31",
                                         intervals=[], n_snapshots=0, min_interval_days=20).to_dict()
        assert "4897" not in blk["reported_read"]
        assert "times per year" not in blk["reported_read"]
        assert blk["reported_ratio"] == _pytest.approx(0.4897, abs=1e-4)
        assert "49%" in blk["reported_read"]
        assert blk["reported_suspect"] is False

    def test_guard_suppresses_impossible_value(self):
        """A value impossible even after one ÷100 recovery → not displayed."""
        blk = tn.assemble_turnover_block(reported_ratio=5000.0, reported_as_of="2024-12-31",
                                         intervals=[], n_snapshots=0, min_interval_days=20).to_dict()
        assert blk["reported_suspect"] is True
        assert blk["reported_ratio"] is None
        assert blk["reported_read"] == tn.SUSPECT_READ
        assert "times per year" not in blk["reported_read"] and "%" not in blk["reported_read"]

    def test_config_threshold_respected(self):
        # 700 → one ÷100 recovery → 7.0 (700%). At the default 10.0 bound it
        # displays; a tighter 5.0 bound leaves 7.0 still implausible → suppressed.
        assert tn.interpret_reported_turnover(700.0).ratio == _pytest.approx(7.0)
        r = tn.interpret_reported_turnover(700.0, implausible_max=5.0)
        assert r.suspect is True and r.ratio is None

    def test_soft_band_flags_but_displays(self):
        r = tn.interpret_reported_turnover(6.74)          # 674%, in [500%,1000%]
        assert r.ratio == _pytest.approx(6.74) and r.soft_flag is True and not r.suspect

    def test_sentence_gating(self):
        # guard trips → no plain-language "times per year"/"of the portfolio" line
        for raw in (5000.0, None):
            blk = tn.assemble_turnover_block(reported_ratio=raw, reported_as_of=None,
                                             intervals=[], n_snapshots=0, min_interval_days=20)
            assert "times per year" not in blk.reported_read
            assert "of the portfolio" not in blk.reported_read

    def test_asof_note_present_and_honest(self):
        assert tn.reported_asof_note("2024-12-31") == "fiscal year ending 2024-12-31"
        assert "not disclosed" in tn.reported_asof_note(None)
        # dashboard line carries the fiscal note when a value shows
        blk = tn.assemble_turnover_block(reported_ratio=0.4897, reported_as_of="2024-12-31",
                                         intervals=[], n_snapshots=0, min_interval_days=20)
        assert "fiscal year ending 2024-12-31" in blk.dashboard_line

    def test_suspect_flag_in_data_quality_line(self):
        from fund_analyzer import data_quality as dq
        analysis = {"rows_ext": [1] * 5, "coverage": 0.9, "holdings_full": True,
                    "holdings_as_of": "2026-06-01"}
        turnover = {"reported_suspect": True}
        line = dq.assess(analysis, turnover=turnover).line
        assert "failed a plausibility check" in line

    def test_determinism(self):
        f = lambda: tn.assemble_turnover_block(reported_ratio=48.97, reported_as_of="2024-12-31",
                                               intervals=[], n_snapshots=0, min_interval_days=20).to_dict()
        assert f() == f()
