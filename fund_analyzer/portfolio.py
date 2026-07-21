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


# ===========================================================================
#  Constrained optimizer + frontier tracer + named portfolios (Phase 3, §5)
# ===========================================================================


@dataclass
class NamedPortfolio:
    """A weight vector with its (native-frequency) moments and label."""

    name: str
    weights: np.ndarray
    mean: float
    std: float
    sharpe: float | None
    feasible: bool = True
    note: str | None = None

    def to_dict(self, tickers: list[str]) -> dict[str, Any]:
        return {
            "name": self.name,
            "weights": {t: float(w) for t, w in zip(tickers, self.weights)},
            "mean": self.mean, "std": self.std, "sharpe": self.sharpe,
            "feasible": self.feasible, "note": self.note,
        }


@dataclass
class FrontierPoint:
    std: float
    mean: float
    weights: np.ndarray


@dataclass
class FrontierTrace:
    points: list[FrontierPoint]
    mvp: NamedPortfolio
    allow_shorts: bool
    max_weight: float | None
    warnings: list[str] = field(default_factory=list)

    @property
    def stds(self) -> list[float]:
        return [p.std for p in self.points]

    @property
    def means(self) -> list[float]:
        return [p.mean for p in self.points]


def _bounds(n: int, allow_shorts: bool, max_weight: float | None) -> list[tuple]:
    if allow_shorts:
        lo = -abs(max_weight) if max_weight is not None else None
        hi = abs(max_weight) if max_weight is not None else None
        return [(lo, hi)] * n
    hi = float(max_weight) if max_weight is not None else 1.0
    return [(0.0, hi)] * n


def _make_portfolio(name: str, w: np.ndarray, m, C, rf: float, feasible=True, note=None) -> NamedPortfolio:
    mu = mpt.portfolio_mean(w, m)
    sd = mpt.portfolio_std(w, C)
    return NamedPortfolio(name, np.asarray(w, float), mu, sd,
                          mpt.sharpe_ratio(mu, sd, rf), feasible, note)


def _solve_min_variance(
    m, C, target_mu=None, allow_shorts=False, max_weight=None, x0=None, restarts=3,
):
    """Minimize wCwᵀ s.t. Σw=1 (and m·w=target_mu if given), with the bounds.

    Multiple SLSQP restarts on convergence failure; returns the successful
    ``OptimizeResult`` or None.
    """
    from scipy.optimize import minimize

    m = np.asarray(m, float)
    C = np.asarray(C, float)
    n = C.shape[0]
    cons = [{"type": "eq", "fun": lambda w: w.sum() - 1.0}]
    if target_mu is not None:
        cons.append({"type": "eq", "fun": (lambda w, t=float(target_mu): float(m @ w) - t)})
    bounds = _bounds(n, allow_shorts, max_weight)
    starts = [x0 if x0 is not None else np.ones(n) / n, np.ones(n) / n]
    # add extreme-asset starts to escape poor local basins
    starts.append(np.eye(n)[int(np.argmax(m))])
    starts.append(np.eye(n)[int(np.argmin(m))])
    best = None
    for i, start in enumerate(starts[: 1 + restarts]):
        res = minimize(lambda w: float(w @ C @ w), np.asarray(start, float),
                       method="SLSQP", bounds=bounds, constraints=cons,
                       options={"ftol": 1e-12, "maxiter": 1000})
        if res.success and (best is None or res.fun < best.fun):
            best = res
    return best


def constrained_mvp(m, C, allow_shorts=False, max_weight=None, rf=0.0) -> NamedPortfolio:
    """The minimum-variance portfolio under Σw=1, w≥0 (unless shorts), and the
    optional per-asset cap. Falls back to the closed form when unconstrained."""
    n = np.asarray(C).shape[0]
    if allow_shorts and max_weight is None:
        w = mpt.mvp_weights(C)                       # Prop 5.9 closed form
        return _make_portfolio("Minimum-variance portfolio", w, m, C, rf)
    res = _solve_min_variance(m, C, None, allow_shorts, max_weight)
    if res is None:
        return _make_portfolio("Minimum-variance portfolio", np.ones(n) / n, m, C, rf,
                               feasible=False, note="optimizer did not converge")
    return _make_portfolio("Minimum-variance portfolio", res.x, m, C, rf)


def tangency_portfolio(m, C, rf=0.0, allow_shorts=False, max_weight=None) -> NamedPortfolio:
    """Max-Sharpe (tangency) portfolio under the constraints.

    **Hidden layer (§5.3):** the tangency portfolio is the "error maximizer" —
    extremely sensitive to the estimated mean vector. The caller must attach the
    instability caveat and show the §7.4 resampled cloud; this function just
    solves it.
    """
    from scipy.optimize import minimize

    m = np.asarray(m, float)
    C = np.asarray(C, float)
    n = C.shape[0]
    bounds = _bounds(n, allow_shorts, max_weight)
    cons = [{"type": "eq", "fun": lambda w: w.sum() - 1.0}]

    def neg_sharpe(w):
        sd = np.sqrt(max(float(w @ C @ w), 1e-18))
        return -(float(m @ w) - rf) / sd

    starts = [np.ones(n) / n, np.eye(n)[int(np.argmax(m))], mpt.mvp_weights(C) if allow_shorts and max_weight is None else np.ones(n) / n]
    best = None
    for start in starts:
        s = np.asarray(start, float)
        if not allow_shorts:
            s = np.clip(s, 0, None)
            s = s / s.sum() if s.sum() > 0 else np.ones(n) / n
        res = minimize(neg_sharpe, s, method="SLSQP", bounds=bounds, constraints=cons,
                       options={"ftol": 1e-12, "maxiter": 1000})
        if res.success and (best is None or res.fun < best.fun):
            best = res
    note = ("The tangency portfolio is highly sensitive to the estimated mean "
            "returns — small changes in the sample flip it entirely (see the "
            "resampled frontier cloud).")
    if best is None:
        return _make_portfolio("Tangency portfolio", np.ones(n) / n, m, C, rf,
                               feasible=False, note="optimizer did not converge; " + note)
    return _make_portfolio("Tangency portfolio", best.x, m, C, rf, note=note)


def equal_weight(m, C, rf=0.0) -> NamedPortfolio:
    n = np.asarray(C).shape[0]
    return _make_portfolio("Equal weight", np.ones(n) / n, m, C, rf)


def trace_frontier(m, C, allow_shorts=False, max_weight=None, n_points=40, rf=0.0) -> FrontierTrace:
    """Trace the EFFICIENT frontier from the constrained MVP up to max μᵢ.

    Sweeps target μ, warm-starting each solve from the previous solution, then
    enforces monotonicity (σ non-decreasing in μ) — re-solving or dropping any
    non-monotone outlier left by a numerical hiccup (§5.2)."""
    m = np.asarray(m, float)
    C = np.asarray(C, float)
    n = C.shape[0]
    warnings: list[str] = []
    mvp = constrained_mvp(m, C, allow_shorts, max_weight, rf)
    mu_lo = mvp.mean
    mu_hi = float(np.max(m))
    if allow_shorts and max_weight is None:
        mu_hi = mu_lo + 2.0 * (float(np.max(m)) - mu_lo + 1e-9)   # extend the line
    if mu_hi <= mu_lo:
        return FrontierTrace([FrontierPoint(mvp.std, mvp.mean, mvp.weights)], mvp,
                             allow_shorts, max_weight, ["degenerate μ range"])
    targets = np.linspace(mu_lo, mu_hi, n_points)
    points: list[FrontierPoint] = [FrontierPoint(mvp.std, mvp.mean, mvp.weights)]
    x0 = mvp.weights
    for target in targets[1:]:
        res = _solve_min_variance(m, C, target, allow_shorts, max_weight, x0=x0)
        if res is None:
            continue
        w = res.x
        points.append(FrontierPoint(mpt.portfolio_std(w, C), mpt.portfolio_mean(w, m), w))
        x0 = w
    # monotonicity repair: sort by mean; drop points whose σ dips below the prior
    points.sort(key=lambda p: p.mean)
    repaired: list[FrontierPoint] = []
    for p in points:
        if repaired and p.std < repaired[-1].std - 1e-7:
            warnings.append(f"dropped a non-monotone frontier point at μ={p.mean:.4f}")
            continue
        repaired.append(p)
    return FrontierTrace(repaired, mvp, allow_shorts, max_weight, warnings)


def unconstrained_frontier_points(m, C, n_points=40, mu_span=None) -> list[FrontierPoint]:
    """The theoretical (short-sales-allowed) frontier via the closed form
    (Prop 5.10). Rendered as a dashed reference line."""
    line = mpt.frontier_line(m, C)
    mvp_mu = line.mvp_mu
    span = mu_span if mu_span is not None else 1.5 * (float(np.max(m)) - mvp_mu + 1e-9)
    mus = np.linspace(mvp_mu, mvp_mu + span, n_points)
    return [FrontierPoint(np.sqrt(max(line.variance(mu), 0.0)), float(mu), line.weights(mu))
            for mu in mus]


# --- CML, dominance, efficiency gap (§5.3–5.4) -----------------------------


def cml_points(rf: float, tangency: NamedPortfolio, n_points=20, sigma_max=None) -> list[tuple[float, float]]:
    """Capital Market Line: the line from (0, rF) through the tangency portfolio
    (Prop 5.7 is its two-asset backbone). Returns (σ, μ) points."""
    if tangency.std <= 0:
        return [(0.0, rf)]
    slope = (tangency.mean - rf) / tangency.std
    smax = sigma_max if sigma_max is not None else tangency.std * 1.5
    return [(s, rf + slope * s) for s in np.linspace(0.0, smax, n_points)]


@dataclass
class EfficiencyGap:
    dominated: bool
    delta_mu: float | None      # extra mean available at the same σ
    delta_sigma: float | None   # volatility reducible at the same μ
    frontier_mu_at_sigma: float | None
    frontier_sigma_at_mu: float | None


def efficiency_gap(current: NamedPortfolio, frontier: FrontierTrace) -> EfficiencyGap:
    """Def 5.1/5.2 read-out: at the portfolio's σ, the max attainable μ (Δμ);
    at its μ, the min attainable σ (Δσ). Descriptive, historical-sample framing."""
    if not frontier.points:
        return EfficiencyGap(False, None, None, None, None)
    stds = np.array([p.std for p in frontier.points])
    means = np.array([p.mean for p in frontier.points])
    # max μ on the frontier reachable at ≤ current σ (same risk, more return)
    reachable = means[stds <= current.std + 1e-9]
    mu_at_sigma = float(np.max(reachable)) if len(reachable) else None
    # min σ on the frontier reaching ≥ current μ (same return, less risk)
    enough = stds[means >= current.mean - 1e-9]
    sigma_at_mu = float(np.min(enough)) if len(enough) else None
    delta_mu = (mu_at_sigma - current.mean) if mu_at_sigma is not None else None
    delta_sigma = (current.std - sigma_at_mu) if sigma_at_mu is not None else None
    dominated = bool((delta_mu is not None and delta_mu > 1e-6)
                     or (delta_sigma is not None and delta_sigma > 1e-6))
    return EfficiencyGap(dominated, delta_mu, delta_sigma, mu_at_sigma, sigma_at_mu)


# ===========================================================================
#  Descriptive analytics + market proxy + resampled cloud (Phase 5, §4/§7.4)
# ===========================================================================


def resolve_market_proxy(tickers_or_holdings, explicit: str | None = None) -> tuple[str, str]:
    """Pick the market proxy for β (Def 5.3), reusing the benchmark resolver's
    region check (§4): US-dominant→VTI, global→ACWI, intl-dominant→ACWX. Returns
    (proxy, source). An explicit config value always wins."""
    if explicit:
        return explicit.upper(), "configured"
    from . import benchmark as bench

    if isinstance(tickers_or_holdings, Mapping):
        holdings = [{"symbol": t, "weight": w} for t, w in tickers_or_holdings.items()]
    elif tickers_or_holdings and isinstance(tickers_or_holdings[0], Mapping):
        holdings = list(tickers_or_holdings)
    else:
        holdings = [{"symbol": t, "weight": 1.0} for t in tickers_or_holdings]
    region, detail = bench.holdings_region(holdings)
    proxy = {"us": "VTI", "intl": "ACWX", "global": "ACWI"}.get(region or "us", "VTI")
    return proxy, f"portfolio is {region or 'US'}-listed ({detail})"


@dataclass
class AssetRow:
    ticker: str
    weight: float
    mean_annual: float
    se_annual: float
    sigma_annual: float
    beta: float | None
    sharpe: float | None


@dataclass
class PortfolioAnalysis:
    """Descriptive statistics for the held portfolio (§4) — the always-computed
    layer, independent of any optimization."""

    tickers: list[str]
    weights: np.ndarray
    asset_rows: list[AssetRow]
    mean: float
    std: float
    mean_annual: float
    std_annual: float
    sharpe: float | None
    beta: float | None
    hhi: float | None
    effective_n: float | None
    correlation: np.ndarray
    market_proxy: str
    market_proxy_source: str
    rf_annual: float
    frequency: str

    @property
    def point(self) -> tuple[float, float]:
        """The portfolio as a point in annualized (σ, μ) space."""
        return (self.std_annual, self.mean_annual)


def _weights_vector(tickers: list[str], weights: Mapping[str, float] | np.ndarray) -> np.ndarray:
    if isinstance(weights, Mapping):
        w = np.array([float(weights.get(t, 0.0)) for t in tickers])
    else:
        w = np.asarray(weights, float)
    s = w.sum()
    return w / s if s != 0 else w


def analyze_portfolio(
    est: ReturnEstimates,
    weights: Mapping[str, float] | np.ndarray,
    *,
    market_returns: np.ndarray | pd.Series | None = None,
    market_proxy: str = "",
    market_proxy_source: str = "",
    rf_period: float = 0.0,
) -> PortfolioAnalysis:
    """Per-asset and portfolio-level descriptive analytics over the held weights.

    β (Def 5.3) is measured against ``market_returns`` (the proxy's returns,
    aligned to the same window); when absent β is None. μV/σV via Prop 5.8;
    concentration via the shared HHI/effective-N. Annualized figures are for
    display; Sharpe/β use native-frequency moments.
    """
    from .core import concentration

    w = _weights_vector(est.tickers, weights)
    ppy = est.periods_per_year
    R = est.returns.to_numpy(dtype=float)

    mkt = np.asarray(market_returns, float) if market_returns is not None else None
    if mkt is not None and est.T and len(mkt) != est.T:
        mkt = None  # misaligned; skip β rather than compute a wrong one

    rows: list[AssetRow] = []
    for i, t in enumerate(est.tickers):
        b = mpt.beta(R[:, i], mkt) if mkt is not None else None
        sh = mpt.sharpe_ratio(float(est.m[i]), float(est.sigma[i]), rf_period)
        rows.append(AssetRow(
            ticker=t, weight=float(w[i]),
            mean_annual=float(est.m[i] * ppy), se_annual=float(est.se[i] * ppy),
            sigma_annual=float(est.sigma[i] * np.sqrt(ppy)),
            beta=(None if b is None or not np.isfinite(b) else float(b)),
            sharpe=sh,
        ))

    mu = mpt.portfolio_mean(w, est.m)
    sd = mpt.portfolio_std(w, est.C)
    port_beta = None
    if mkt is not None:
        kv = mpt.portfolio_return_series(w, R)
        b = mpt.beta(kv, mkt)
        port_beta = None if not np.isfinite(b) else float(b)
    hhi, eff_n = concentration([x for x in w if x > 0])
    return PortfolioAnalysis(
        tickers=list(est.tickers), weights=w, asset_rows=rows,
        mean=mu, std=sd, mean_annual=mu * ppy, std_annual=sd * np.sqrt(ppy),
        sharpe=mpt.sharpe_ratio(mu, sd, rf_period), beta=port_beta,
        hhi=hhi, effective_n=eff_n, correlation=est.correlation(),
        market_proxy=market_proxy, market_proxy_source=market_proxy_source,
        rf_annual=rf_period * ppy, frequency=est.frequency,
    )


# --- block bootstrap + resampled frontier cloud (§7.4) ---------------------


def block_bootstrap_indices(n_obs: int, block: int, n_samples: int, seed: int) -> list[np.ndarray]:
    """Moving-block bootstrap index sets (seeded, deterministic).

    Each sample concatenates ⌈T/block⌉ randomly-started contiguous blocks and is
    truncated to T. Preserves short-range autocorrelation the way an i.i.d.
    bootstrap would destroy — the right resampling for return series.
    """
    rng = np.random.RandomState(seed)
    block = max(1, min(block, n_obs))
    n_blocks = int(np.ceil(n_obs / block))
    samples: list[np.ndarray] = []
    for _ in range(n_samples):
        starts = rng.randint(0, n_obs - block + 1, size=n_blocks)
        idx = np.concatenate([np.arange(s, s + block) for s in starts])[:n_obs]
        samples.append(idx)
    return samples


@dataclass
class ResampledCloud:
    frontiers: list[FrontierTrace]
    B: int
    block: int
    seed: int
    enabled: bool = True


def resampled_frontier_cloud(
    returns: pd.DataFrame,
    *,
    B: int = 100,
    block: int = 4,
    seed: int = 12345,
    frequency: str = "weekly",
    shrinkage_enabled: bool = True,
    shrinkage_target: str = "constant_correlation",
    expected_return_mode: str = "historical",
    rf_period: float = 0.0,
    custom_means: Mapping[str, float] | None = None,
    allow_shorts: bool = False,
    max_weight: float | None = None,
    n_points: int = 25,
    enabled: bool = True,
) -> ResampledCloud:
    """Bootstrap the return history B times and re-trace the constrained frontier
    each time — the cloud that shows how unstable the "optimal" line is (§7.4).
    Seeded and deterministic; ``enabled=False`` skips the work entirely."""
    if not enabled:
        return ResampledCloud([], B, block, seed, enabled=False)
    T = len(returns)
    idx_samples = block_bootstrap_indices(T, block, B, seed)
    frontiers: list[FrontierTrace] = []
    for idx in idx_samples:
        boot = returns.iloc[idx]
        est = estimate(
            boot, frequency=frequency, shrinkage_enabled=shrinkage_enabled,
            shrinkage_target=shrinkage_target, expected_return_mode=expected_return_mode,
            rf_period=rf_period, custom_means=custom_means,
        )
        try:
            frontiers.append(trace_frontier(est.m, est.C, allow_shorts, max_weight, n_points, rf_period))
        except Exception:  # noqa: BLE001 — a degenerate bootstrap sample is skipped
            log.debug("resampled frontier failed on a bootstrap draw", exc_info=True)
    return ResampledCloud(frontiers, B, block, seed, enabled=True)


# ===========================================================================
#  What-if rebalancing + compliance framing (Phase 6, §6/§9)
# ===========================================================================

#: Fixed compliance boilerplate (like the report DISCLAIMER, these are the
#: disclaimer itself and are exempt from the banned-phrase check on generated
#: narrative — §6.3, §9).
WHATIF_DISCLAIMER = (
    "Hypothetical allocation computed from historical sample statistics — "
    "not a recommendation."
)
CHANGE_LIST_TITLE = "Changes required to reach this hypothetical allocation"
PORTFOLIO_DISCLAIMER = (
    "Frontier and named portfolios are artifacts of historical sample statistics "
    "with substantial estimation error; they are not predictions or advice."
)


def recompute_moments(m, C, weights, rf: float = 0.0, betas=None) -> dict[str, Any]:
    """The live what-if recompute — μV, σV, Sharpe, βV for arbitrary weights.

    This is exactly what the browser does client-side from the serialized
    (m, C, rF, βs): weights auto-renormalize (the raw sum is returned so the UI
    can show it), βV = Σ wᵢβᵢ (linear in the asset betas)."""
    w = np.asarray(weights, float)
    raw_sum = float(w.sum())
    wn = w / raw_sum if raw_sum != 0 else w
    mu = mpt.portfolio_mean(wn, m)
    sd = mpt.portfolio_std(wn, C)
    beta = float(np.dot(wn, np.asarray(betas, float))) if betas is not None else None
    return {"mean": mu, "std": sd, "sharpe": mpt.sharpe_ratio(mu, sd, rf),
            "beta": beta, "raw_sum": raw_sum}


@dataclass
class Change:
    ticker: str
    current_weight: float
    target_weight: float
    delta_weight: float
    delta_shares: float | None
    delta_dollars: float | None


def change_list(
    current: Mapping[str, float],
    target: Mapping[str, float],
    *,
    prices: Mapping[str, float] | None = None,
    total_value: float | None = None,
) -> list[Change]:
    """Per-position Δweight and — when shares+prices are known (formats A/C) —
    Δshares and Δ$ to reach a hypothetical allocation (§6.2). Descriptive only;
    rendered under :data:`CHANGE_LIST_TITLE`, never as "suggested trades"."""
    tickers = sorted(set(current) | set(target))
    out: list[Change] = []
    for t in tickers:
        cw = float(current.get(t, 0.0))
        tw = float(target.get(t, 0.0))
        dw = tw - cw
        dd = ds = None
        if total_value is not None:
            dd = dw * total_value
            price = (prices or {}).get(t)
            if price:
                ds = dd / price
        out.append(Change(t, cw, tw, dw, ds, dd))
    return out


def preset_scenarios(
    est: ReturnEstimates,
    current_weights: Mapping[str, float] | np.ndarray,
    *,
    rf_period: float = 0.0,
    allow_shorts: bool = False,
    max_weight: float | None = None,
) -> dict[str, NamedPortfolio]:
    """The §6.2 preset allocations: current, constrained MVP, tangency, equal weight."""
    w = _weights_vector(est.tickers, current_weights)
    return {
        "current": _make_portfolio("Current", w, est.m, est.C, rf_period),
        "mvp": constrained_mvp(est.m, est.C, allow_shorts, max_weight, rf_period),
        "tangency": tangency_portfolio(est.m, est.C, rf_period, allow_shorts, max_weight),
        "equal_weight": equal_weight(est.m, est.C, rf_period),
    }


# --- compliance-clean descriptive narrative (§9, §12.6) --------------------


def describe_portfolio(
    analysis: PortfolioAnalysis,
    gap: "EfficiencyGap | None" = None,
    window: str | None = None,
) -> list[str]:
    """Descriptive portfolio narrative — every sentence historical-sample framed
    and run through the app-wide banned-phrase filter (§9). No recommendation,
    no "should", no "optimal for you"."""
    from .report.narrative import check_compliance

    sentences: list[str] = []

    def emit(text: str) -> None:
        if text and not check_compliance(text):
            sentences.append(text)

    win = f"over {window}" if window else "over the sampled window"
    emit(f"In the historical sample {win}, the portfolio's mean return was "
         f"{analysis.mean_annual * 100:.1f}% annualized with volatility "
         f"{analysis.std_annual * 100:.1f}%.")
    if analysis.sharpe is not None:
        emit(f"Its historical Sharpe ratio was {analysis.sharpe:.2f} at the stated risk-free rate.")
    if analysis.beta is not None:
        emit(f"Historical beta versus {analysis.market_proxy} was {analysis.beta:.2f} "
             "(a description of past co-movement, not a forecast).")
    if analysis.effective_n is not None:
        emit(f"Concentration: an effective count of {analysis.effective_n:.1f} positions "
             f"across {len(analysis.tickers)} holdings (HHI {analysis.hhi:.3f}).")
    if gap is not None and gap.dominated:
        if gap.delta_mu and gap.delta_mu > 1e-6:
            emit(f"Portfolios existed in the historical sample with the same volatility "
                 f"and {gap.delta_mu * 100:.1f} pp higher mean return.")
        if gap.delta_sigma and gap.delta_sigma > 1e-6:
            emit(f"Portfolios existed in the historical sample with the same mean return "
                 f"and {gap.delta_sigma * 100:.1f} pp lower volatility.")
    return sentences
