"""Phase 1 tests — the §1 mathematical spec is the test suite.

Each Capiński–Zastawniak proposition/theorem gets a named test asserting the
implementation in ``fund_analyzer.mpt`` satisfies it exactly (analytic, offline,
deterministic). The star exhibit is §12.1: the portfolio-return identity holds
on simple returns and FAILS on log returns.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy.optimize import minimize

from fund_analyzer import mpt


def _cov(sigmas, corr):
    """Build a covariance from a vector of stdevs and a correlation matrix."""
    d = np.diag(sigmas)
    return d @ np.asarray(corr) @ d


# ---------------------------------------------------------------------------
#  §12.1 — the simple-vs-log return identity (Prop 5.1)
# ---------------------------------------------------------------------------


class TestProp5_1ReturnIdentity:
    def test_prop_5_1_holds_on_simple_returns(self):
        rng = np.random.RandomState(0)
        simple = rng.normal(0.001, 0.02, size=(200, 4))
        w = np.array([0.4, 0.3, 0.2, 0.1])
        kv = mpt.portfolio_return_series(w, simple)          # Σ wᵢKᵢ
        assert np.allclose(kv, simple @ w, atol=1e-15)        # exact
        # the portfolio's own simple return each period IS the weighted average
        assert np.allclose(kv, (simple * w).sum(axis=1), atol=1e-15)

    def test_prop_5_1_fails_on_log_returns(self):
        rng = np.random.RandomState(1)
        simple = rng.normal(0.002, 0.03, size=(200, 3))
        w = np.array([0.5, 0.3, 0.2])
        kv_simple = mpt.portfolio_return_series(w, simple)
        # true portfolio log return vs the (wrong) weighted average of log returns
        portfolio_log = np.log1p(kv_simple)
        weighted_avg_of_logs = np.log1p(simple) @ w
        # they must NOT be equal — proving the math uses simple returns
        assert not np.allclose(portfolio_log, weighted_avg_of_logs, atol=1e-6)


# ---------------------------------------------------------------------------
#  §12.2 — analytic fixtures, hand-computable
# ---------------------------------------------------------------------------


class TestProp5_8:
    def test_prop_5_8_mean_and_variance(self):
        m = np.array([0.10, 0.05])
        C = _cov([0.2, 0.1], [[1, 0.3], [0.3, 1]])
        w = np.array([0.6, 0.4])
        assert mpt.portfolio_mean(w, m) == pytest.approx(0.08)
        assert mpt.portfolio_variance(w, C) == pytest.approx(float(w @ C @ w))


class TestThm5_2:
    @pytest.mark.parametrize("seed", range(8))
    def test_thm_5_2_two_asset_variance_equals_wCw(self, seed):
        rng = np.random.RandomState(seed)
        s1, s2 = rng.uniform(0.05, 0.4, 2)
        rho = rng.uniform(-0.99, 0.99)
        w1 = rng.uniform(-1, 2)
        w2 = 1 - w1
        cov12 = rho * s1 * s2
        C = np.array([[s1 * s1, cov12], [cov12, s2 * s2]])
        w = np.array([w1, w2])
        assert mpt.two_asset_variance(w1, w2, s1, s2, cov12) == pytest.approx(
            mpt.portfolio_variance(w, C)
        )


class TestProp5_3:
    @pytest.mark.parametrize("rho", [-0.9, -0.5, 0.0, 0.5, 0.9])
    @pytest.mark.parametrize("w1", [0.0, 0.25, 0.5, 0.75, 1.0])
    def test_prop_5_3_no_shorts_variance_bounded_by_max(self, rho, w1):
        # With no short sales, σ²V ≤ max(σ₁², σ₂²) for any admissible weights.
        s1, s2 = 0.3, 0.15
        w = np.array([w1, 1 - w1])
        cov12 = rho * s1 * s2
        C = np.array([[s1 * s1, cov12], [cov12, s2 * s2]])
        var = mpt.portfolio_variance(w, C)
        assert var <= max(s1 * s1, s2 * s2) + 1e-12


class TestProp5_4:
    def test_prop_5_4_rho_plus_one_zero_variance(self):
        s1, s2 = 0.3, 0.2
        w1, w2 = mpt.zero_variance_weights(s1, s2, +1.0)
        assert (w1, w2) == pytest.approx((-s2 / (s1 - s2), s1 / (s1 - s2)))
        C = _cov([s1, s2], [[1, 1], [1, 1]])   # ρ = +1
        assert mpt.portfolio_variance([w1, w2], C) == pytest.approx(0.0, abs=1e-12)
        assert w1 + w2 == pytest.approx(1.0)

    def test_prop_5_4_rho_minus_one_zero_variance(self):
        s1, s2 = 0.3, 0.2
        w1, w2 = mpt.zero_variance_weights(s1, s2, -1.0)
        assert (w1, w2) == pytest.approx((s2 / (s1 + s2), s1 / (s1 + s2)))
        C = _cov([s1, s2], [[1, -1], [-1, 1]])  # ρ = −1
        assert mpt.portfolio_variance([w1, w2], C) == pytest.approx(0.0, abs=1e-12)
        assert w1 >= 0 and w2 >= 0 and w1 + w2 == pytest.approx(1.0)


class TestProp5_7:
    @pytest.mark.parametrize("w1", [-0.5, 0.0, 0.3, 1.0, 1.5])
    def test_prop_5_7_risky_plus_riskfree(self, w1):
        s1 = 0.25
        # risk-free asset has zero variance and zero covariance
        C = np.array([[s1 * s1, 0.0], [0.0, 0.0]])
        w = np.array([w1, 1 - w1])
        assert mpt.portfolio_std(w, C) == pytest.approx(mpt.risky_riskfree_std(w1, s1))
        assert mpt.portfolio_std(w, C) == pytest.approx(abs(w1) * s1)


class TestProp5_9MVP:
    @pytest.mark.parametrize("seed", range(5))
    def test_prop_5_9_mvp_closed_form_equals_numerical(self, seed):
        rng = np.random.RandomState(seed)
        n = 5
        sig = rng.uniform(0.1, 0.4, n)
        # 4n observations of n variables: corrcoef of an n×n sample is rank n−1
        # (singular), so the closed-form inverse would only work by float noise.
        A = rng.normal(size=(n, 4 * n))
        corr = np.corrcoef(A)                      # full-rank ⇒ PD correlation
        C = _cov(sig, corr)
        w_closed = mpt.mvp_weights(C)
        # numerical: minimize wCwᵀ s.t. Σw = 1 (shorts allowed)
        res = minimize(
            lambda w: w @ C @ w, x0=np.ones(n) / n, method="SLSQP",
            constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}],
            options={"ftol": 1e-12, "maxiter": 500},
        )
        assert np.allclose(w_closed, res.x, atol=1e-5)
        assert w_closed.sum() == pytest.approx(1.0)


class TestProp5_10_11TwoFund:
    def test_prop_5_10_weights_affine_in_mu(self):
        m = np.array([0.12, 0.08, 0.05])
        C = _cov([0.3, 0.2, 0.15], [[1, 0.2, 0.1], [0.2, 1, 0.3], [0.1, 0.3, 1]])
        line = mpt.frontier_line(m, C)
        # w(μ) linear in μ: second difference is zero
        w1 = line.weights(0.06)
        w2 = line.weights(0.09)
        w3 = line.weights(0.12)
        assert np.allclose(w3 - w2, w2 - w1, atol=1e-10)   # equal spacing ⇒ equal steps

    def test_prop_5_11_two_fund_theorem(self):
        m = np.array([0.12, 0.08, 0.05])
        C = _cov([0.3, 0.2, 0.15], [[1, 0.2, 0.1], [0.2, 1, 0.3], [0.1, 0.3, 1]])
        line = mpt.frontier_line(m, C)
        wa = line.weights(0.06)   # w′
        wb = line.weights(0.11)   # w″
        # any third frontier portfolio is an affine combination of w′ and w″
        target = 0.09
        c = (target - 0.11) / (0.06 - 0.11)
        combo = mpt.two_fund_combination(wa, wb, c)
        assert np.allclose(combo, line.weights(target), atol=1e-10)
        assert mpt.portfolio_mean(combo, m) == pytest.approx(target)


class TestProp5_12Efficiency:
    def test_prop_5_12_kkt_condition_holds_on_frontier(self):
        m = np.array([0.12, 0.08, 0.05, 0.10])
        C = _cov([0.3, 0.2, 0.15, 0.25],
                 [[1, 0.2, 0.1, 0.15], [0.2, 1, 0.3, 0.05],
                  [0.1, 0.3, 1, 0.2], [0.15, 0.05, 0.2, 1]])
        line = mpt.frontier_line(m, C)
        # γ > 0 characterizes the EFFICIENT half — targets above the MVP mean.
        for target in (line.mvp_mu + 0.01, line.mvp_mu + 0.03, line.mvp_mu + 0.05):
            w = line.weights(target)
            check = mpt.check_efficiency_condition(w, m, C)
            assert check.residual < 1e-8      # γwC = m − μu holds
            assert check.gamma > 0            # efficient half
        # below the MVP mean the same line holds but γ < 0 (inefficient half)
        below = mpt.check_efficiency_condition(line.weights(line.mvp_mu - 0.02), m, C)
        assert below.residual < 1e-8 and below.gamma < 0

    def test_prop_5_12_non_frontier_has_residual(self):
        m = np.array([0.12, 0.08, 0.05])
        C = _cov([0.3, 0.2, 0.15], [[1, 0.2, 0.1], [0.2, 1, 0.3], [0.1, 0.3, 1]])
        w = np.array([0.9, 0.05, 0.05])   # arbitrary, not on the frontier
        assert mpt.check_efficiency_condition(w, m, C).residual > 1e-6


class TestThm5_5:
    @pytest.mark.parametrize("rho", [-0.8, -0.3, 0.0, 0.4, 0.8])
    def test_thm_5_5_two_asset_mvp_equals_optimizer(self, rho):
        s1, s2 = 0.3, 0.2
        s0 = mpt.two_asset_mvp_weight(s1, s2, rho, allow_short=True)
        cov12 = rho * s1 * s2
        C = np.array([[s1 * s1, cov12], [cov12, s2 * s2]])
        res = minimize(
            lambda x: mpt.portfolio_variance([x[0], 1 - x[0]], C),
            x0=[0.5], method="Nelder-Mead", options={"xatol": 1e-10, "fatol": 1e-14},
        )
        assert s0 == pytest.approx(res.x[0], abs=1e-4)

    def test_thm_5_5_clipping_when_no_shorts(self):
        # a σ pair whose unclipped s₀ falls outside [0,1]
        assert 0.0 <= mpt.two_asset_mvp_weight(0.5, 0.1, 0.95, allow_short=False) <= 1.0
        raw = mpt.two_asset_mvp_weight(0.5, 0.1, 0.95, allow_short=True)
        clipped = mpt.two_asset_mvp_weight(0.5, 0.1, 0.95, allow_short=False)
        if raw < 0:
            assert clipped == 0.0
        elif raw > 1:
            assert clipped == 1.0


class TestDef5_3AndThm5_13:
    def test_def_5_3_beta_market_is_one_cash_is_zero(self):
        rng = np.random.RandomState(3)
        km = rng.normal(0.001, 0.02, 300)
        assert mpt.beta(km, km) == pytest.approx(1.0)
        cash = np.full(300, 0.0008)       # constant → zero covariance
        assert mpt.beta(cash, km) == pytest.approx(0.0, abs=1e-12)

    def test_thm_5_13_sml_recovers_rf_and_market_premium_exact(self):
        # Construct returns exactly on the SML (ε = 0): Kᵢ = rF + βᵢ(K_M − rF).
        rng = np.random.RandomState(7)
        rf = 0.0006
        km = rng.normal(0.0015, 0.02, 400)
        betas = np.array([0.5, 0.8, 1.0, 1.3, 1.7])
        assets = np.array([rf + b * (km - rf) for b in betas])  # shape (5, 400)
        # 1) estimated betas equal the true betas exactly
        est = np.array([mpt.beta(a, km) for a in assets])
        assert np.allclose(est, betas, atol=1e-9)
        # 2) SML regression of mean return on beta recovers intercept rF, slope μM−rF
        mu_i = assets.mean(axis=1)
        mu_m = km.mean()
        X = np.column_stack([np.ones_like(betas), est])
        coef, *_ = np.linalg.lstsq(X, mu_i, rcond=None)
        assert coef[0] == pytest.approx(rf, abs=1e-9)              # intercept
        assert coef[1] == pytest.approx(mu_m - rf, abs=1e-9)       # slope
        # 3) the SML formula reproduces each mean
        for b, mi in zip(betas, mu_i):
            assert mpt.sml_expected_return(rf, mu_m, b) == pytest.approx(mi, abs=1e-9)

    def test_thm_5_13_sml_recovers_with_noise_approximately(self):
        rng = np.random.RandomState(11)
        rf = 0.0006
        km = rng.normal(0.0015, 0.02, 2000)
        betas = np.array([0.6, 1.0, 1.4])
        eps = rng.normal(0, 0.005, size=(3, 2000))
        assets = np.array([rf + b * (km - rf) for b in betas]) + eps
        est = np.array([mpt.beta(a, km) for a in assets])
        assert np.allclose(est, betas, atol=0.05)


class TestDominance:
    def test_def_5_1_dominance_pairs(self):
        # higher mean AND lower risk ⇒ dominates
        assert mpt.dominates(0.10, 0.20, 0.08, 0.25)
        # equal mean, lower risk ⇒ dominates (strict in σ)
        assert mpt.dominates(0.10, 0.18, 0.10, 0.25)
        # higher mean but higher risk ⇒ neither dominates
        assert not mpt.dominates(0.12, 0.30, 0.10, 0.20)
        assert not mpt.dominates(0.10, 0.20, 0.12, 0.30)
        # identical ⇒ no strict dominance
        assert not mpt.dominates(0.10, 0.20, 0.10, 0.20)

    def test_def_5_2_efficient_points_not_dominated(self):
        # a hand-built frontier: increasing μ requires increasing σ
        frontier = [(0.05, 0.10), (0.08, 0.14), (0.11, 0.22), (0.13, 0.32)]
        for mu, s in frontier:
            others = [p for p in frontier if p != (mu, s)]
            assert not mpt.is_dominated(mu, s, others)
        # an interior (dominated) point below the frontier
        assert mpt.is_dominated(0.06, 0.30, frontier)
