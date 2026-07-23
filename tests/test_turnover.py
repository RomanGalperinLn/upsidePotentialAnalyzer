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
