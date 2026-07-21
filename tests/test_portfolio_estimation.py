"""Phase 2 tests (§12.3) — return estimation + in-house Ledoit–Wolf.

The Ledoit–Wolf constant-correlation estimator is validated against a
brute-force reference computed directly from the paper's definitions (explicit
loops) — the rigorous form of "equals published example values". Also: a
singular N>T sample covariance becomes invertible after shrinkage and the MVP
solve succeeds; SE = σ/√T; the condition number is reported; alignment and the
short-history policies; and the expected-return modes.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import mpt, portfolio


# --- brute-force Ledoit–Wolf constant-correlation reference ----------------


def _lw_cc_reference(X):
    """Literal LW (2004) constant-correlation shrinkage, explicit loops."""
    T, N = X.shape
    Xm = X - X.mean(axis=0)
    S = (Xm.T @ Xm) / T
    var = np.diag(S)
    num = sum(S[i, j] / np.sqrt(var[i] * var[j])
              for i in range(N) for j in range(N) if i != j)
    r_bar = num / (N * (N - 1))
    F = np.array([[var[i] if i == j else r_bar * np.sqrt(var[i] * var[j])
                   for j in range(N)] for i in range(N)])
    pi_mat = np.array([[np.mean((Xm[:, i] * Xm[:, j] - S[i, j]) ** 2)
                        for j in range(N)] for i in range(N)])
    pi = pi_mat.sum()

    def theta(k, i, j):
        return np.mean((Xm[:, k] ** 2 - S[k, k]) * (Xm[:, i] * Xm[:, j] - S[i, j]))

    rho = sum(pi_mat[i, i] for i in range(N))
    for i in range(N):
        for j in range(N):
            if i != j:
                rho += (r_bar / 2) * (np.sqrt(var[j] / var[i]) * theta(i, i, j)
                                      + np.sqrt(var[i] / var[j]) * theta(j, i, j))
    gamma = np.sum((S - F) ** 2)
    delta = max(0.0, min(1.0, (pi - rho) / gamma / T))
    return delta * F + (1 - delta) * S, delta


class TestLedoitWolf:
    @pytest.mark.parametrize("seed", range(6))
    def test_lw_matches_bruteforce_reference(self, seed):
        rng = np.random.RandomState(seed)
        X = rng.normal(0, 0.02, size=(120, 5))
        sigma, delta = portfolio.ledoit_wolf_constant_correlation(X)
        ref_sigma, ref_delta = _lw_cc_reference(X)
        assert delta == pytest.approx(ref_delta, abs=1e-12)
        assert np.allclose(sigma, ref_sigma, atol=1e-12)

    def test_delta_in_unit_interval_and_symmetric_pd(self):
        rng = np.random.RandomState(0)
        X = rng.normal(0, 0.02, size=(80, 6))
        sigma, delta = portfolio.ledoit_wolf_constant_correlation(X)
        assert 0.0 <= delta <= 1.0
        assert np.allclose(sigma, sigma.T)
        assert np.all(np.linalg.eigvalsh(sigma) > 0)   # positive-definite

    def test_singular_sample_becomes_invertible_and_mvp_solves(self):
        # N > T ⇒ the sample covariance is singular; shrinkage repairs it.
        rng = np.random.RandomState(1)
        X = rng.normal(0, 0.02, size=(8, 15))          # T=8 < N=15
        S = np.cov(X, rowvar=False, ddof=1)
        assert np.linalg.matrix_rank(S) < 15           # singular
        sigma, delta = portfolio.ledoit_wolf_constant_correlation(X)
        assert np.all(np.linalg.eigvalsh(sigma) > 0)   # invertible
        w = mpt.mvp_weights(sigma)                     # the solve that fails on S
        assert w.sum() == pytest.approx(1.0)
        assert np.isfinite(w).all()

    def test_identity_target_also_pd(self):
        rng = np.random.RandomState(2)
        X = rng.normal(0, 0.02, size=(10, 12))
        sigma, delta = portfolio.ledoit_wolf_identity(X)
        assert 0.0 <= delta <= 1.0
        assert np.all(np.linalg.eigvalsh(sigma) > 0)


# --- return estimation ------------------------------------------------------


def _prices(seed, n_assets=4, n_days=400, start="2021-01-01"):
    rng = np.random.RandomState(seed)
    idx = pd.bdate_range(start, periods=n_days)
    out = {}
    for a in range(n_assets):
        rets = rng.normal(0.0004, 0.012, n_days)
        out[f"A{a}"] = pd.Series(100 * np.cumprod(1 + rets), index=idx)
    return out


class TestEstimation:
    def test_se_equals_sigma_over_sqrt_t(self):
        est = portfolio.estimate_from_prices(_prices(0), frequency="weekly", min_obs=20)
        assert np.allclose(est.se, est.sigma / np.sqrt(est.T))
        assert est.T > 0 and est.condition_number >= 1.0

    def test_shrinkage_reported_and_reduces_condition_number(self):
        # 12 assets, ~52 weekly obs → shrinkage should lower the condition number
        est = portfolio.estimate_from_prices(_prices(3, n_assets=12, n_days=380),
                                             frequency="weekly", min_obs=20)
        assert 0.0 <= est.shrinkage_intensity <= 1.0
        assert est.condition_number <= est.condition_number_sample + 1e-6

    def test_n_over_t_half_warning(self):
        # 20 assets over ~24 weekly obs → N clearly > T/2
        est = portfolio.estimate_from_prices(_prices(4, n_assets=20, n_days=120),
                                             frequency="weekly", min_obs=10)
        assert est.n_over_t_half
        assert any("N > T/2" in w or "N=" in w for w in est.warnings)

    def test_expected_return_modes(self):
        prices = _prices(5)
        hist = portfolio.estimate_from_prices(prices, expected_return_mode="historical",
                                              frequency="weekly", min_obs=20)
        zero = portfolio.estimate_from_prices(prices, expected_return_mode="zero_excess",
                                              rf_period=0.001, frequency="weekly", min_obs=20)
        assert np.allclose(zero.m, 0.001)              # all at rF
        cust = portfolio.estimate_from_prices(
            prices, expected_return_mode="custom",
            custom_means={t: 0.002 for t in hist.tickers},
            frequency="weekly", min_obs=20)
        assert np.allclose(cust.m, 0.002)


class TestAlignmentPolicy:
    def _mixed_prices(self):
        # A0/A1 long history; A2 short (starts late) → caps the common window
        rng = np.random.RandomState(9)
        long_idx = pd.bdate_range("2020-01-01", periods=500)
        short_idx = pd.bdate_range("2023-06-01", periods=80)
        mk = lambda idx: pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, len(idx))), index=idx)
        return {"A0": mk(long_idx), "A1": mk(long_idx), "SHORT": mk(short_idx)}

    def test_drop_policy_drops_short_asset(self):
        frame, info = portfolio.align_returns(self._mixed_prices(), "weekly",
                                              min_obs=52, short_history_policy="drop")
        assert "SHORT" not in frame.columns
        assert any(d["ticker"] == "SHORT" for d in info.dropped)
        assert info.observations >= 52

    def test_truncate_policy_keeps_short_window(self):
        frame, info = portfolio.align_returns(self._mixed_prices(), "weekly",
                                              min_obs=52, short_history_policy="truncate")
        assert "SHORT" in frame.columns
        assert info.observations < 52
        assert any("only" in w for w in info.warnings)

    def test_error_policy_raises(self):
        with pytest.raises(ValueError, match="refusing"):
            portfolio.align_returns(self._mixed_prices(), "weekly",
                                    min_obs=52, short_history_policy="error")

    def test_common_window_disclosed(self):
        frame, info = portfolio.align_returns(_prices(0), "weekly", min_obs=20)
        assert info.window_start and info.window_end and info.observations == len(frame)
