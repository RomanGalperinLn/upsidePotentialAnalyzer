"""Portfolio engine — estimation, frontier tracing, analytics (pure).

Sits on top of the pure theory in :mod:`fund_analyzer.mpt`. Everything here is
deterministic and offline: it consumes return *series* (the provider layer
fetches them elsewhere) and produces the estimates and portfolios the GUI/CLI/
report render. The estimation honesty required by the spec — standard errors on
every mean, Ledoit–Wolf shrinkage of the covariance, the condition number, the
N>T/2 warning, the disclosed data window — lives in :class:`ReturnEstimates`.

Phase 2 (this section): return estimation + in-house Ledoit–Wolf shrinkage.
Later phases add the constrained optimizer, resampled cloud, descriptive
analytics, and fund look-through.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping

import numpy as np
import pandas as pd

from . import mpt
from .analytics import to_returns

log = logging.getLogger(__name__)

#: Trading periods per year by return frequency (for DISPLAY annualization only;
#: all math runs at the native frequency).
PERIODS_PER_YEAR: dict[str, float] = {"daily": 252.0, "weekly": 52.0, "monthly": 12.0}


# ===========================================================================
#  Ledoit–Wolf shrinkage (in-house; NOT scikit-learn — §3.3 packaging layer)
# ===========================================================================


def ledoit_wolf_constant_correlation(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit–Wolf (2004) shrinkage toward the constant-correlation target.

    A faithful port of the authors' ``covCor`` estimator. Given a T×N matrix of
    returns it returns ``(Sigma, delta)`` where ``Sigma = δF + (1−δ)S`` — S the
    sample covariance (1/T), F the constant-correlation target (every pair given
    the average sample correlation) — and δ∈[0,1] the analytically optimal
    shrinkage intensity. Sample cov uses 1/T (the LW convention); the estimator
    is well-conditioned even when N>T, where S alone is singular.
    """
    X = np.asarray(returns, dtype=float)
    t, n = X.shape
    Xm = X - X.mean(axis=0)
    sample = (Xm.T @ Xm) / t                       # S, biased (1/T) per LW
    if n == 1:
        return sample, 0.0
    var = np.diag(sample).reshape(-1, 1)           # column of variances
    sqrtvar = np.sqrt(var)
    # --- constant-correlation target F: f_ij = r̄√(s_ii s_jj), f_ii = s_ii ---
    outer_std = sqrtvar @ sqrtvar.T
    r_bar = (np.sum(sample / outer_std) - n) / (n * (n - 1))
    prior = r_bar * outer_std
    np.fill_diagonal(prior, var.flatten())
    # --- π̂ = Σ_ij π_ij, π_ij = (1/T)Σ_t (x̃_it x̃_jt − s_ij)² = [(x̃²)ᵀ(x̃²)/T] − S² ---
    Y = Xm ** 2
    phi_mat = (Y.T @ Y) / t - sample ** 2
    phi = float(np.sum(phi_mat))
    # --- ρ̂ = Σ_i π_ii + Σ_{i≠j} ρ_ij, with the asymptotic cross-terms ϑ ---
    # ϑ_ii,ij = (1/T)Σ_t x̃_it³ x̃_jt − s_ii s_ij  = term1 − var·S
    # ϑ_jj,ij = (1/T)Σ_t x̃_it x̃_jt³ − s_jj s_ij  = term1ᵀ − S·varᵀ
    term1 = ((Xm ** 3).T @ Xm) / t
    theta_ii = term1 - var * sample                 # ϑ_ii,ij
    theta_jj = term1.T - sample * var.T             # ϑ_jj,ij
    coef_a = (1.0 / sqrtvar) * sqrtvar.T            # √(s_jj/s_ii)
    coef_b = sqrtvar * (1.0 / sqrtvar).T            # √(s_ii/s_jj)
    rho_off = (r_bar / 2.0) * (coef_a * theta_ii + coef_b * theta_jj)
    np.fill_diagonal(rho_off, 0.0)
    rho = float(np.sum(np.diag(phi_mat)) + np.sum(rho_off))
    # --- γ̂ = ‖F − S‖²_F, and the optimal intensity δ = clip(κ/T, 0, 1) ---
    gamma = float(np.linalg.norm(sample - prior, "fro") ** 2)
    if gamma <= 0:
        return sample, 0.0
    delta = float(max(0.0, min(1.0, ((phi - rho) / gamma) / t)))
    sigma = delta * prior + (1.0 - delta) * sample
    return sigma, delta


def ledoit_wolf_identity(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit–Wolf (2004b) well-conditioned shrinkage toward μ·I.

    Shrinks the sample covariance toward a scaled identity μI (μ = mean sample
    variance): ``Sigma = δμI + (1−δ)S``. Short, closed-form, always PD.
    """
    X = np.asarray(returns, dtype=float)
    t, n = X.shape
    Xm = X - X.mean(axis=0)
    sample = (Xm.T @ Xm) / t
    mu = float(np.trace(sample) / n)
    identity = np.eye(n)
    d2 = float(np.linalg.norm(sample - mu * identity, "fro") ** 2)
    if d2 <= 0:
        return sample, 0.0
    b_bar2 = 0.0
    for k in range(t):
        xk = Xm[k].reshape(-1, 1)
        b_bar2 += float(np.linalg.norm(xk @ xk.T - sample, "fro") ** 2)
    b_bar2 /= t * t
    b2 = min(b_bar2, d2)
    delta = float(b2 / d2)
    sigma = delta * mu * identity + (1.0 - delta) * sample
    return sigma, delta


def shrink_covariance(returns: np.ndarray, target: str = "constant_correlation") -> tuple[np.ndarray, float]:
    """Dispatch to the requested Ledoit–Wolf target (default constant-correlation)."""
    if str(target).lower() in ("identity", "diag", "scaled_identity"):
        return ledoit_wolf_identity(returns)
    return ledoit_wolf_constant_correlation(returns)


# ===========================================================================
#  Return estimation (alignment, means/SEs, covariance)
# ===========================================================================


@dataclass
class AlignmentInfo:
    tickers: list[str]
    observations: int
    frequency: str
    window_start: str | None
    window_end: str | None
    dropped: list[dict[str, Any]] = field(default_factory=list)   # short-history drops
    warnings: list[str] = field(default_factory=list)


@dataclass
class ReturnEstimates:
    """Sample statistics with the estimation-error disclosures (§3, §7)."""

    tickers: list[str]
    m: np.ndarray                 # expected-return vector (native frequency)
    C: np.ndarray                 # covariance actually used (shrunk if enabled)
    C_sample: np.ndarray          # raw sample covariance (ddof=1)
    sigma: np.ndarray             # per-asset stdev (ddof=1)
    se: np.ndarray                # standard error of each mean = σ/√T
    returns: pd.DataFrame         # the aligned simple-return matrix
    T: int
    frequency: str
    periods_per_year: float
    window_start: str | None
    window_end: str | None
    shrinkage_enabled: bool
    shrinkage_target: str
    shrinkage_intensity: float
    condition_number: float
    condition_number_sample: float
    n_over_t_half: bool
    expected_return_mode: str
    dropped: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    # -- display helpers -----------------------------------------------------

    @property
    def n(self) -> int:
        return len(self.tickers)

    def annualized_mean(self) -> np.ndarray:
        return self.m * self.periods_per_year

    def annualized_sigma(self) -> np.ndarray:
        return self.sigma * np.sqrt(self.periods_per_year)

    def annualized_se(self) -> np.ndarray:
        return self.se * self.periods_per_year

    def correlation(self) -> np.ndarray:
        d = np.sqrt(np.diag(self.C_sample))
        with np.errstate(divide="ignore", invalid="ignore"):
            corr = self.C_sample / np.outer(d, d)
        return np.nan_to_num(corr, nan=0.0)


def align_returns(
    prices_by_asset: Mapping[str, pd.Series],
    frequency: str = "weekly",
    min_obs: int = 52,
    short_history_policy: str = "drop",
) -> tuple[pd.DataFrame, AlignmentInfo]:
    """Compute aligned simple returns; apply the short-history policy (§3.1).

    The youngest asset caps the common (inner-join) window. If that window has
    fewer than ``min_obs`` observations the policy decides:
      * ``drop``     — drop the shortest-history assets until the window is long
                       enough (each drop flagged with its own history length);
      * ``truncate`` — keep the short common window, with a warning;
      * ``error``    — raise a ValueError.
    """
    freq = frequency if frequency in PERIODS_PER_YEAR else "weekly"
    series = {t: to_returns(s, freq) for t, s in prices_by_asset.items()}
    series = {t: s for t, s in series.items() if s is not None and len(s) >= 2}
    dropped: list[dict[str, Any]] = []
    warnings: list[str] = []

    if not series:
        return pd.DataFrame(), AlignmentInfo([], 0, freq, None, None, dropped,
                                             ["no usable return history for any asset"])

    def common_window(keys: list[str]) -> pd.DatetimeIndex:
        idx = None
        for k in keys:
            idx = series[k].index if idx is None else idx.intersection(series[k].index)
        return idx if idx is not None else pd.DatetimeIndex([])

    keep = list(series.keys())
    if short_history_policy == "drop":
        # greedily drop the latest-starting asset until the window is long enough
        while keep:
            idx = common_window(keep)
            if len(idx) >= min_obs or len(keep) <= 1:
                break
            youngest = max(keep, key=lambda k: series[k].index[0])
            dropped.append({"ticker": youngest, "reason": "short_history",
                            "own_observations": int(len(series[youngest])),
                            "own_start": str(series[youngest].index[0])[:10]})
            keep.remove(youngest)
    idx = common_window(keep)
    if short_history_policy == "error" and len(idx) < min_obs:
        raise ValueError(
            f"common return window is {len(idx)} {freq} observations "
            f"(< portfolio_min_obs={min_obs}); refusing per short_history_policy=error"
        )
    if len(idx) < min_obs:
        warnings.append(
            f"common window is only {len(idx)} {freq} observations (< {min_obs}); "
            "estimates are especially noisy"
        )
    frame = pd.DataFrame({t: series[t].reindex(idx) for t in keep}).dropna()
    for d in dropped:
        warnings.append(f"dropped {d['ticker']} — only {d['own_observations']} "
                        f"{freq} obs from {d['own_start']} (short history)")
    info = AlignmentInfo(
        tickers=list(frame.columns), observations=len(frame), frequency=freq,
        window_start=str(frame.index[0])[:10] if len(frame) else None,
        window_end=str(frame.index[-1])[:10] if len(frame) else None,
        dropped=dropped, warnings=warnings,
    )
    return frame, info


def estimate(
    returns: pd.DataFrame,
    *,
    frequency: str = "weekly",
    shrinkage_enabled: bool = True,
    shrinkage_target: str = "constant_correlation",
    expected_return_mode: str = "historical",
    rf_period: float = 0.0,
    custom_means: Mapping[str, float] | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
    dropped: list[dict[str, Any]] | None = None,
    base_warnings: list[str] | None = None,
) -> ReturnEstimates:
    """Turn an aligned simple-return matrix into :class:`ReturnEstimates`.

    Means carry standard errors (SE = σ/√T, §3.2); the covariance is Ledoit–Wolf
    shrunk by default (§3.3) with the intensity and condition number reported;
    N>T/2 raises a warning. ``expected_return_mode`` swaps the mean vector:
    ``historical`` (sample means), ``zero_excess`` (all at rF — collapses the
    frontier to a risk-only exercise), or ``custom`` (user per-asset means).
    """
    tickers = list(returns.columns)
    R = returns.to_numpy(dtype=float)
    T, N = R.shape
    freq = frequency if frequency in PERIODS_PER_YEAR else "weekly"
    ppy = PERIODS_PER_YEAR[freq]
    warnings = list(base_warnings or [])

    sample_mean = R.mean(axis=0)
    sigma = R.std(axis=0, ddof=1) if T > 1 else np.zeros(N)
    se = sigma / np.sqrt(T) if T > 0 else np.full(N, np.nan)
    C_sample = np.cov(R, rowvar=False, ddof=1) if T > 1 else np.zeros((N, N))
    C_sample = np.atleast_2d(C_sample)

    # expected-return vector per mode
    mode = str(expected_return_mode).lower()
    if mode == "zero_excess":
        m = np.full(N, rf_period)
    elif mode == "custom" and custom_means:
        m = np.array([float(custom_means.get(t, sample_mean[i])) for i, t in enumerate(tickers)])
    else:
        mode = "historical"
        m = sample_mean

    # covariance: shrink (default) or raw sample
    if shrinkage_enabled and T > 1 and N >= 1:
        C, delta = shrink_covariance(R, shrinkage_target)
    else:
        C, delta = C_sample, 0.0

    cond = mpt.condition_number(C) if N >= 1 else 1.0
    cond_sample = mpt.condition_number(C_sample) if (N >= 1 and T > N) else float("inf")
    n_over_t_half = N > T / 2
    if n_over_t_half:
        warnings.append(
            f"N={N} assets vs T={T} observations (N > T/2): the sample covariance "
            "is unreliable; Ledoit–Wolf shrinkage is doing heavy lifting"
        )
    if not shrinkage_enabled and cond > mpt.NEAR_SINGULAR_COND:
        warnings.append(f"covariance is ill-conditioned (cond≈{cond:.1e}); enable shrinkage")

    return ReturnEstimates(
        tickers=tickers, m=m, C=C, C_sample=C_sample, sigma=sigma, se=se,
        returns=returns, T=T, frequency=freq, periods_per_year=ppy,
        window_start=window_start, window_end=window_end,
        shrinkage_enabled=bool(shrinkage_enabled), shrinkage_target=str(shrinkage_target),
        shrinkage_intensity=delta, condition_number=cond, condition_number_sample=cond_sample,
        n_over_t_half=n_over_t_half, expected_return_mode=mode,
        dropped=list(dropped or []), warnings=warnings,
    )


def estimate_from_prices(
    prices_by_asset: Mapping[str, pd.Series],
    *,
    frequency: str = "weekly",
    min_obs: int = 52,
    short_history_policy: str = "drop",
    **estimate_kwargs: Any,
) -> ReturnEstimates:
    """Convenience: align price series then estimate in one call."""
    frame, info = align_returns(prices_by_asset, frequency, min_obs, short_history_policy)
    return estimate(
        frame, frequency=info.frequency, window_start=info.window_start,
        window_end=info.window_end, dropped=info.dropped, base_warnings=info.warnings,
        **estimate_kwargs,
    )
