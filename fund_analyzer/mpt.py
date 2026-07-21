"""Mean-variance portfolio theory — the §1 mathematical core (pure).

This module implements the Markowitz/CAPM propositions and theorems from the
spec (Capiński–Zastawniak Ch. 5 numbering) *literally*: each function is one
definition/proposition/theorem, and correctness is defined as satisfying those
statements. The theory doubles as the test suite (see ``tests/test_mpt.py``,
with cases named ``test_prop_5_9_mvp_closed_form`` etc.).

Conventions (matching the spec's notation):
* ``m``  — 1-D array of expected returns, one per asset, at the native frequency.
* ``C``  — N×N covariance matrix (symmetric, positive-definite for the closed
           forms; the estimation layer guarantees this via shrinkage).
* ``u``  — the ones vector.
* ``w``  — 1-D weight array summing to 1.
* ``rF`` — the per-period risk-free rate.

**Hidden layer — simple vs log returns.** Prop 5.1 (portfolio return = weighted
average of asset returns) holds for **simple (arithmetic) returns only**; it is
false for log returns. Everything here assumes simple returns at the chosen
frequency. ``tests/test_mpt.py`` asserts the identity holds exactly on simple
returns and fails on log returns.

Everything is pure numpy: no I/O, no randomness, deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# A covariance whose condition number exceeds this is flagged as ill-conditioned
# by the estimation layer; the closed forms still run but the caller is warned.
NEAR_SINGULAR_COND = 1e10


def _asarray(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


# --- Prop 5.1: portfolio return is the weighted average --------------------


def portfolio_return_series(weights, asset_returns) -> np.ndarray:
    """Prop 5.1: KV = Σ wᵢKᵢ — the portfolio's return each period.

    ``asset_returns`` is a T×N array (rows = periods, columns = assets) of
    **simple** returns; ``weights`` is length N. Returns the length-T portfolio
    return series. This identity is exact for simple returns and FALSE for log
    returns — the distinction the whole feature rests on.
    """
    R = _asarray(asset_returns)
    w = _asarray(weights)
    return R @ w


# --- Prop 5.8: portfolio mean and variance ---------------------------------


def portfolio_mean(weights, m) -> float:
    """Prop 5.8: μV = m·wᵀ (expected portfolio return)."""
    return float(_asarray(m) @ _asarray(weights))


def portfolio_variance(weights, C) -> float:
    """Prop 5.8: σ²V = w C wᵀ (portfolio variance)."""
    w = _asarray(weights)
    return float(w @ _asarray(C) @ w)


def portfolio_std(weights, C) -> float:
    """Portfolio volatility √(w C wᵀ) (≥ 0; clips tiny negatives from roundoff)."""
    return float(np.sqrt(max(portfolio_variance(weights, C), 0.0)))


# --- Thm 5.2: two-asset variance -------------------------------------------


def two_asset_variance(w1: float, w2: float, s1: float, s2: float, cov12: float) -> float:
    """Thm 5.2: Var = w₁²σ₁² + w₂²σ₂² + 2w₁w₂Cov(K₁,K₂)."""
    return w1 * w1 * s1 * s1 + w2 * w2 * s2 * s2 + 2.0 * w1 * w2 * cov12


# --- Prop 5.7: risky + risk-free two-asset portfolio -----------------------


def risky_riskfree_std(w1: float, s1: float) -> float:
    """Prop 5.7: σV = |w₁|σ₁ for a risky asset (w₁) plus risk-free (w₂=1−w₁).

    The risk-free leg has zero variance and zero covariance, so all portfolio
    volatility comes from the risky weight. This is the algebraic backbone of
    the Capital Market Line (§5.3).
    """
    return abs(w1) * s1


# --- Def 5.3: beta ----------------------------------------------------------


def beta(asset_returns, market_returns) -> float:
    """Def 5.3: βV = Cov(KV, KM) / σ²M.

    ``asset_returns`` and ``market_returns`` are aligned length-T simple-return
    arrays. Uses the sample covariance/variance (ddof=1). Returns nan if the
    market has zero variance.
    """
    a = _asarray(asset_returns)
    mkt = _asarray(market_returns)
    if len(a) < 2 or len(mkt) < 2:
        return float("nan")
    var_m = float(np.var(mkt, ddof=1))
    if var_m <= 0:
        return float("nan")
    cov = float(np.cov(a, mkt, ddof=1)[0][1])
    return cov / var_m


# --- Thm 5.13: Security Market Line / CAPM ---------------------------------


def sml_expected_return(rf: float, mu_market: float, beta_v: float) -> float:
    """Thm 5.13: μV = rF + (μM − rF)·βV (the CAPM/SML expected return)."""
    return rf + (mu_market - rf) * beta_v


# --- Def 5.1 / 5.2: dominance and efficiency -------------------------------


def dominates(mu1: float, s1: float, mu2: float, s2: float, tol: float = 1e-12) -> bool:
    """Def 5.1: asset/portfolio 1 dominates 2 iff μ₁ ≥ μ₂ and σ₁ ≤ σ₂, strictly
    in at least one. Higher mean, no more risk."""
    if mu1 >= mu2 - tol and s1 <= s2 + tol:
        return (mu1 > mu2 + tol) or (s1 < s2 - tol)
    return False


def is_dominated(mu: float, s: float, cloud) -> bool:
    """Def 5.2: True if some (μ, σ) in ``cloud`` dominates the point (mu, s)."""
    return any(dominates(cm, cs, mu, s) for cm, cs in cloud)


# --- Prop 5.4: zero-variance weights when ρ = ±1 ---------------------------


def zero_variance_weights(s1: float, s2: float, rho: float) -> tuple[float, float]:
    """Prop 5.4: weights giving σV = 0 for a perfectly (anti)correlated pair.

    ρ = +1, σ₁ ≠ σ₂ → w₁ = −σ₂/(σ₁−σ₂), w₂ = σ₁/(σ₁−σ₂) (shorting required).
    ρ = −1            → w₁ =  σ₂/(σ₁+σ₂), w₂ = σ₁/(σ₁+σ₂) (both long).
    Raises for other ρ (no exact zero-variance two-asset solution exists).
    """
    if abs(rho - 1.0) < 1e-9:
        if abs(s1 - s2) < 1e-15:
            raise ValueError("ρ=+1 with σ₁=σ₂ has no zero-variance solution")
        return -s2 / (s1 - s2), s1 / (s1 - s2)
    if abs(rho + 1.0) < 1e-9:
        return s2 / (s1 + s2), s1 / (s1 + s2)
    raise ValueError("zero-variance two-asset weights exist only for ρ = ±1")


# --- Thm 5.5: two-asset minimum-variance portfolio -------------------------


def two_asset_mvp_weight(s1: float, s2: float, rho: float, allow_short: bool = True) -> float:
    """Thm 5.5: s₀ = (σ₂² − ρσ₁σ₂)/(σ₁² + σ₂² − 2ρσ₁σ₂) — the MVP weight on
    asset 1. Clipped to [0, 1] when short sales are banned."""
    denom = s1 * s1 + s2 * s2 - 2.0 * rho * s1 * s2
    if abs(denom) < 1e-18:
        return 0.5
    s0 = (s2 * s2 - rho * s1 * s2) / denom
    if not allow_short:
        return float(min(1.0, max(0.0, s0)))
    return float(s0)


# --- Prop 5.9: the global minimum-variance portfolio (closed form) ---------


def mvp_weights(C) -> np.ndarray:
    """Prop 5.9: w = uC⁻¹ / (uC⁻¹uᵀ) — the global minimum-variance portfolio.

    Uses ``solve`` rather than an explicit inverse for numerical stability.
    """
    C = _asarray(C)
    n = C.shape[0]
    u = np.ones(n)
    cinv_u = np.linalg.solve(C, u)
    return cinv_u / float(u @ cinv_u)


# --- Prop 5.8/5.10/5.11: the minimum-variance line (two-fund theorem) -------


@dataclass
class FrontierAffine:
    """The minimum-variance line ``w(μ) = g + h·μ`` (Prop 5.10 — weights are
    affine in the target mean) plus the (A, B, D, Δ) scalars used to derive it."""

    g: np.ndarray
    h: np.ndarray
    A: float
    B: float
    D: float

    @property
    def delta(self) -> float:
        return self.A * self.D - self.B * self.B

    def weights(self, target_mu: float) -> np.ndarray:
        return self.g + self.h * target_mu

    def variance(self, target_mu: float) -> float:
        """σ²V(μ) = (A μ² − 2B μ + D)/Δ — the frontier parabola in (σ², μ)."""
        return (self.A * target_mu * target_mu - 2.0 * self.B * target_mu + self.D) / self.delta

    @property
    def mvp_mu(self) -> float:
        """The mean of the global MVP, μ = B/A (vertex of the parabola)."""
        return self.B / self.A


def frontier_line(m, C) -> FrontierAffine:
    """Derive the unconstrained minimum-variance line from ``m`` and ``C``.

    Minimizing ½ w C wᵀ subject to m·wᵀ = μ and u·wᵀ = 1 gives the classic
    closed form with scalars A = uC⁻¹uᵀ, B = uC⁻¹mᵀ, D = mC⁻¹mᵀ, Δ = AD − B²,
    and affine weights w(μ) = g + hμ where
      g = (D·(C⁻¹u) − B·(C⁻¹m)) / Δ,   h = (A·(C⁻¹m) − B·(C⁻¹u)) / Δ.
    """
    m = _asarray(m)
    C = _asarray(C)
    n = C.shape[0]
    u = np.ones(n)
    cinv_u = np.linalg.solve(C, u)
    cinv_m = np.linalg.solve(C, m)
    A = float(u @ cinv_u)
    B = float(u @ cinv_m)
    D = float(m @ cinv_m)
    delta = A * D - B * B
    if abs(delta) < 1e-18:
        raise ValueError("degenerate frontier (Δ≈0): expected returns collinear with ones")
    g = (D * cinv_u - B * cinv_m) / delta
    h = (A * cinv_m - B * cinv_u) / delta
    return FrontierAffine(g=g, h=h, A=A, B=B, D=D)


def frontier_weights_for_mu(m, C, target_mu: float) -> np.ndarray:
    """Prop 5.10: unconstrained frontier weights achieving expected return
    ``target_mu`` (short sales allowed). Affine in ``target_mu``."""
    return frontier_line(m, C).weights(target_mu)


def two_fund_combination(w1, w2, c: float) -> np.ndarray:
    """Prop 5.11 (two-fund theorem): any frontier portfolio is c·w′ + (1−c)·w″
    for two distinct frontier portfolios w′, w″."""
    return c * _asarray(w1) + (1.0 - c) * _asarray(w2)


# --- Prop 5.12: the efficiency (KKT/Lagrange) condition --------------------


@dataclass
class EfficiencyCheck:
    gamma: float
    mu: float
    residual: float

    @property
    def satisfied(self) -> bool:
        return self.residual < 1e-6 and self.gamma > 0


def check_efficiency_condition(weights, m, C) -> EfficiencyCheck:
    """Prop 5.12: an efficient portfolio satisfies γ·wC = m − μ·u for some
    γ > 0, μ ∈ ℝ. Equivalently wC = a·m + b·u with a = 1/γ, b = −μ/γ.

    We recover (a, b) by least squares (regress wC on the columns m and u),
    then report γ = 1/a, μ = −b/a and the residual ‖wC − a m − b u‖. A frontier
    solution drives the residual to ≈ 0 with γ > 0.
    """
    w = _asarray(weights)
    m = _asarray(m)
    C = _asarray(C)
    lhs = w @ C                       # wC
    X = np.column_stack([m, np.ones_like(m)])   # regressors [m, u]
    coef, *_ = np.linalg.lstsq(X, lhs, rcond=None)
    a, b = float(coef[0]), float(coef[1])
    residual = float(np.linalg.norm(lhs - X @ coef))
    gamma = 1.0 / a if abs(a) > 1e-18 else float("inf")
    mu = -b / a if abs(a) > 1e-18 else float("nan")
    return EfficiencyCheck(gamma=gamma, mu=mu, residual=residual)


# --- Sharpe & annualization helpers (used across the feature) --------------


def sharpe_ratio(mu_v: float, sigma_v: float, rf: float) -> float | None:
    """(μV − rF)/σV at the native frequency; None if σV ≤ 0."""
    if sigma_v <= 0:
        return None
    return (mu_v - rf) / sigma_v


def annualize_mean(mu_period: float, periods_per_year: float) -> float:
    """Simple-return mean annualization for DISPLAY only (×f)."""
    return mu_period * periods_per_year


def annualize_std(sigma_period: float, periods_per_year: float) -> float:
    """Volatility annualization for DISPLAY only (×√f)."""
    return sigma_period * np.sqrt(periods_per_year)


def condition_number(C) -> float:
    """Condition number of the covariance (ill-conditioning → garbage C⁻¹)."""
    return float(np.linalg.cond(_asarray(C)))
