"""Phase 3 tests (§12.4) — constrained optimizer, frontier tracer, named portfolios.

Solutions respect w≥0, Σw=1, and max_weight; the constrained frontier is
monotone; the constrained MVP variance is ≥ the unconstrained MVP variance; and
when the constraints are slack the constrained solution matches the closed form.
"""

from __future__ import annotations

import numpy as np
import pytest

from fund_analyzer import mpt, portfolio


def _cov(sigmas, corr):
    d = np.diag(sigmas)
    return d @ np.asarray(corr) @ d


# A "friendly" case: positively correlated, similar σ ⇒ the unconstrained MVP is
# already all-positive, so no-shorts constraints are slack.
FRIENDLY_M = np.array([0.010, 0.012, 0.009, 0.011])
FRIENDLY_C = _cov([0.05, 0.055, 0.048, 0.052],
                  [[1.0, 0.6, 0.5, 0.55], [0.6, 1.0, 0.45, 0.5],
                   [0.5, 0.45, 1.0, 0.4], [0.55, 0.5, 0.4, 1.0]])

# A 3-asset case exercised under a max_weight cap.
BINDING_M = np.array([0.02, 0.01, 0.015])
BINDING_C = _cov([0.10, 0.12, 0.11],
                 [[1.0, -0.7, 0.8], [-0.7, 1.0, -0.6], [0.8, -0.6, 1.0]])

# A 2-asset case whose UNCONSTRAINED MVP shorts: high correlation, unequal σ
# (Thm 5.5 s₀ > 1 ⇒ negative weight on the high-vol asset).
SHORT_M = np.array([0.02, 0.01])
SHORT_C = _cov([0.10, 0.30], [[1.0, 0.95], [0.95, 1.0]])


class TestConstrainedMVP:
    def test_weights_nonneg_and_sum_one(self):
        mvp = portfolio.constrained_mvp(BINDING_M, BINDING_C, allow_shorts=False)
        assert mvp.weights.sum() == pytest.approx(1.0)
        assert np.all(mvp.weights >= -1e-9)

    def test_max_weight_respected(self):
        mvp = portfolio.constrained_mvp(FRIENDLY_M, FRIENDLY_C, allow_shorts=False, max_weight=0.4)
        assert mvp.weights.max() <= 0.4 + 1e-6
        assert mvp.weights.sum() == pytest.approx(1.0)

    def test_prop_5_9_match_when_constraints_slack(self):
        # unconstrained MVP is all-positive here ⇒ constrained == closed form.
        closed = mpt.mvp_weights(FRIENDLY_C)
        assert np.all(closed >= 0)                      # constraints inactive
        constrained = portfolio.constrained_mvp(FRIENDLY_M, FRIENDLY_C, allow_shorts=False)
        assert np.allclose(constrained.weights, closed, atol=1e-5)

    def test_constrained_variance_ge_unconstrained(self):
        # the unconstrained MVP is the global minimum; constraints can only raise σ².
        uncon_w = mpt.mvp_weights(SHORT_C)
        uncon_var = mpt.portfolio_variance(uncon_w, SHORT_C)
        con = portfolio.constrained_mvp(SHORT_M, SHORT_C, allow_shorts=False)
        assert con.std ** 2 >= uncon_var - 1e-12
        assert np.any(uncon_w < -1e-6)                  # confirm the unconstrained one shorts
        assert np.all(con.weights >= -1e-9)             # constrained one does not


class TestFrontierTrace:
    def test_frontier_monotone_above_mvp(self):
        trace = portfolio.trace_frontier(FRIENDLY_M, FRIENDLY_C, allow_shorts=False, n_points=30)
        stds, means = trace.stds, trace.means
        # σ non-decreasing as μ increases along the efficient frontier
        for i in range(1, len(stds)):
            assert stds[i] >= stds[i - 1] - 1e-7
            assert means[i] >= means[i - 1] - 1e-9

    def test_frontier_points_feasible(self):
        trace = portfolio.trace_frontier(BINDING_M, BINDING_C, allow_shorts=False,
                                         max_weight=0.6, n_points=25)
        for p in trace.points:
            assert p.weights.sum() == pytest.approx(1.0, abs=1e-6)
            assert np.all(p.weights >= -1e-6)
            assert p.weights.max() <= 0.6 + 1e-6

    def test_mvp_is_lowest_variance_on_frontier(self):
        trace = portfolio.trace_frontier(FRIENDLY_M, FRIENDLY_C, allow_shorts=False, n_points=30)
        assert trace.mvp.std == pytest.approx(min(trace.stds), abs=1e-6)


class TestTangency:
    def test_tangency_feasible_and_has_caveat(self):
        tan = portfolio.tangency_portfolio(FRIENDLY_M, FRIENDLY_C, rf=0.001, allow_shorts=False)
        assert tan.weights.sum() == pytest.approx(1.0)
        assert np.all(tan.weights >= -1e-6)
        assert tan.note and "sensitive" in tan.note        # the instability caveat

    def test_tangency_maximizes_sharpe_vs_neighbors(self):
        tan = portfolio.tangency_portfolio(FRIENDLY_M, FRIENDLY_C, rf=0.001, allow_shorts=False)
        rng = np.random.RandomState(0)
        for _ in range(200):
            w = rng.dirichlet(np.ones(len(FRIENDLY_M)))
            mu = mpt.portfolio_mean(w, FRIENDLY_M)
            sd = mpt.portfolio_std(w, FRIENDLY_C)
            sharpe = (mu - 0.001) / sd
            assert sharpe <= tan.sharpe + 1e-6


class TestCMLandEfficiencyGap:
    def test_cml_starts_at_rf_and_passes_through_tangency(self):
        rf = 0.001
        tan = portfolio.tangency_portfolio(FRIENDLY_M, FRIENDLY_C, rf=rf, allow_shorts=False)
        pts = portfolio.cml_points(rf, tan, n_points=10)
        assert pts[0] == pytest.approx((0.0, rf))
        slope = (tan.mean - rf) / tan.std
        for s, mu in pts:
            assert mu == pytest.approx(rf + slope * s)

    def test_efficiency_gap_flags_dominated_portfolio(self):
        trace = portfolio.trace_frontier(FRIENDLY_M, FRIENDLY_C, allow_shorts=False, n_points=40)
        # 100% asset 0 — same σ reaches higher μ on the frontier, so it's dominated
        bad_w = np.array([1.0, 0.0, 0.0, 0.0])
        bad = portfolio._make_portfolio("bad", bad_w, FRIENDLY_M, FRIENDLY_C, 0.001)
        gap = portfolio.efficiency_gap(bad, trace)
        assert gap.dominated
        assert gap.delta_mu is not None and gap.delta_mu > 0
        assert gap.delta_sigma is not None and gap.delta_sigma > 0

    def test_efficiency_gap_mvp_not_dominated_on_sigma(self):
        trace = portfolio.trace_frontier(FRIENDLY_M, FRIENDLY_C, allow_shorts=False, n_points=40)
        gap = portfolio.efficiency_gap(trace.mvp, trace)
        # nothing on the frontier has lower σ than the MVP
        assert gap.delta_sigma is None or gap.delta_sigma <= 1e-6
