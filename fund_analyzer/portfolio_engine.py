"""Portfolio analysis orchestration (§10/§14 phase 8).

Ties the pure layers together into one serializable result: parse the CSV, fetch
price history + fund holdings through *injected* providers (so the whole pipeline
is testable on fakes — §12.9), estimate, analyze, trace the frontier, name the
portfolios, resample the cloud, look through the funds, and assemble the SML and
the descriptive narrative. The only network lives in the injected callables; the
math is all :mod:`fund_analyzer.portfolio` / :mod:`mpt`.

``run_portfolio_analysis`` takes:
* ``price_history(symbol) -> pandas total-return Series | None``
* ``holdings_lookup(symbol) -> (holdings, full_bool) | None`` (None ⇒ direct asset)
optional ``sector_lookup(symbol) -> str | None``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from . import mpt, portfolio
from . import portfolio_csv as pcsv
from . import portfolio_lookthrough as plt
from .analytics import to_returns, window_slice

log = logging.getLogger(__name__)


@dataclass
class PortfolioSettings:
    freq: str = "weekly"
    window: str = "3y"
    min_obs: int = 52
    short_history_policy: str = "drop"
    allow_shorts: bool = False
    max_weight: float | None = None
    expected_return_mode: str = "historical"
    custom_means: dict[str, float] = field(default_factory=dict)
    market_proxy: str = ""
    rf_annual: float = 0.04
    resampling: dict[str, Any] = field(default_factory=lambda: {"enabled": True, "B": 100, "block": 4, "seed": 12345})
    shrinkage: dict[str, Any] = field(default_factory=lambda: {"enabled": True, "target": "constant_correlation"})
    frontier_points: int = 40

    @classmethod
    def from_config(cls, config: Any, **overrides: Any) -> "PortfolioSettings":
        def g(name, default):
            return getattr(config, name, default)
        s = cls(
            freq=str(g("portfolio_freq", "weekly")),
            window=str(g("portfolio_window", "3y")),
            min_obs=int(g("portfolio_min_obs", 52)),
            short_history_policy=str(g("short_history_policy", "drop")),
            allow_shorts=bool(g("allow_shorts", False)),
            max_weight=g("max_weight", None),
            expected_return_mode=str(g("expected_return_mode", "historical")),
            custom_means=dict(g("portfolio_custom_means", {}) or {}),
            market_proxy=str(g("portfolio_market_proxy", "") or ""),
            rf_annual=float(g("risk_free_annual", 0.04)),
            resampling=dict(g("frontier_resampling", {}) or {"enabled": True, "B": 100, "block": 4, "seed": 12345}),
            shrinkage=dict(g("shrinkage", {}) or {"enabled": True, "target": "constant_correlation"}),
        )
        for k, v in overrides.items():
            if v is not None and hasattr(s, k):
                setattr(s, k, v)
        return s


def _rf_period(rf_annual: float, ppy: float) -> float:
    """Convert the annual risk-free rate to the return frequency correctly (§4)."""
    return (1.0 + rf_annual) ** (1.0 / ppy) - 1.0


def run_portfolio_analysis(
    csv_text: str,
    settings: PortfolioSettings,
    price_history: Callable[[str], Any],
    *,
    holdings_lookup: Callable[[str], Any] | None = None,
    sector_lookup: Callable[[str], Any] | None = None,
    as_of: str | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Run the full portfolio analysis; return a JSON-serializable result dict."""
    steps = {"n": 0}

    def step(label: str) -> None:
        steps["n"] += 1
        if progress:
            try:
                progress(steps["n"], steps["n"], label)
            except Exception:
                log.debug("portfolio progress raised", exc_info=True)

    ppy = portfolio.PERIODS_PER_YEAR.get(settings.freq, 52.0)
    rf_period = _rf_period(settings.rf_annual, ppy)

    # 1. parse
    step("Parsing CSV")
    parsed = pcsv.parse_portfolio_csv(csv_text)
    if not parsed.positions:
        return {"ok": False, "error": "; ".join(parsed.warnings) or "no positions parsed"}

    # 2. price history for every non-cash ticker (windowed total-return series)
    step("Fetching price history")
    price_series: dict[str, Any] = {}
    current_price: dict[str, float] = {}
    for pos in parsed.positions:
        if pos.is_cash:
            continue
        series = price_history(pos.ticker)
        if series is None or len(series) < 2:
            continue
        windowed = window_slice(series, settings.window)
        if len(windowed) >= 2:
            price_series[pos.ticker] = windowed
            current_price[pos.ticker] = float(series.iloc[-1])

    # 3. resolve weights (format A/C need current prices; B is intrinsic)
    parsed = pcsv.resolve_weights(parsed, current_price, as_of=as_of,
                                  allow_shorts=settings.allow_shorts)

    risky = parsed.risky_positions(settings.allow_shorts)
    risky_prices = {p.ticker: price_series[p.ticker] for p in risky if p.ticker in price_series}
    if len(risky_prices) < 2:
        return {"ok": False, "error": "need at least two priced risky assets for a frontier",
                "parsed": _serialize_parsed(parsed)}

    # 4. market proxy + its history
    step("Resolving market proxy")
    proxy, proxy_source = portfolio.resolve_market_proxy(
        {p.ticker: (p.weight or 0.0) for p in risky}, settings.market_proxy or None)
    proxy_series = price_history(proxy)
    proxy_windowed = window_slice(proxy_series, settings.window) if proxy_series is not None else None

    # 5. estimate (align, shrink, SEs)
    step("Estimating returns & covariance")
    try:
        frame, align_info = portfolio.align_returns(
            risky_prices, settings.freq, settings.min_obs, settings.short_history_policy)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "parsed": _serialize_parsed(parsed)}
    est = portfolio.estimate(
        frame, frequency=align_info.frequency, window_start=align_info.window_start,
        window_end=align_info.window_end, dropped=align_info.dropped,
        base_warnings=align_info.warnings,
        shrinkage_enabled=bool(settings.shrinkage.get("enabled", True)),
        shrinkage_target=str(settings.shrinkage.get("target", "constant_correlation")),
        expected_return_mode=settings.expected_return_mode, rf_period=rf_period,
        custom_means=settings.custom_means,
    )
    if est.n < 2:
        return {"ok": False, "error": "fewer than two assets survived estimation",
                "parsed": _serialize_parsed(parsed), "warnings": est.warnings}

    # current risky weights renormalized over the estimated set
    cur = {t: (next((p.weight for p in risky if p.ticker == t), 0.0) or 0.0) for t in est.tickers}
    cur = _renorm(cur)

    # market returns aligned to the estimation window
    market_returns = None
    if proxy_windowed is not None:
        mr = to_returns(proxy_windowed, align_info.frequency).reindex(frame.index)
        if mr.notna().sum() == len(frame):
            market_returns = mr.to_numpy()

    # 6. descriptive analytics
    step("Computing analytics")
    analysis = portfolio.analyze_portfolio(
        est, cur, market_returns=market_returns, market_proxy=proxy,
        market_proxy_source=proxy_source, rf_period=rf_period)

    # 7. frontier + named portfolios + CML + efficiency gap
    step("Tracing efficient frontier")
    trace = portfolio.trace_frontier(est.m, est.C, settings.allow_shorts,
                                     settings.max_weight, settings.frontier_points, rf_period)
    mvp = trace.mvp
    tangency = portfolio.tangency_portfolio(est.m, est.C, rf_period, settings.allow_shorts, settings.max_weight)
    eqw = portfolio.equal_weight(est.m, est.C, rf_period)
    current_port = portfolio._make_portfolio("Current", analysis.weights, est.m, est.C, rf_period)
    cml = portfolio.cml_points(rf_period, tangency)
    gap = portfolio.efficiency_gap(current_port, trace)

    # 8. resampled cloud
    cloud = None
    if settings.resampling.get("enabled", True):
        step("Resampling frontier (bootstrap)")
        cloud = portfolio.resampled_frontier_cloud(
            frame, B=int(settings.resampling.get("B", 100)),
            block=int(settings.resampling.get("block", 4)),
            seed=int(settings.resampling.get("seed", 12345)),
            frequency=align_info.frequency,
            shrinkage_enabled=bool(settings.shrinkage.get("enabled", True)),
            shrinkage_target=str(settings.shrinkage.get("target", "constant_correlation")),
            expected_return_mode=settings.expected_return_mode, rf_period=rf_period,
            custom_means=settings.custom_means, allow_shorts=settings.allow_shorts,
            max_weight=settings.max_weight, n_points=25, enabled=True)

    # 9. look-through
    look = None
    if holdings_lookup is not None:
        step("Fund look-through")
        look = _look_through(cur, holdings_lookup, sector_lookup)

    # 10. SML + narrative
    sml = _sml_data(analysis, est, ppy, settings.rf_annual, market_returns)
    narrative = portfolio.describe_portfolio(analysis, gap, window=settings.window)

    return _assemble(parsed, est, analysis, trace, mvp, tangency, eqw, current_port,
                     cml, gap, cloud, look, sml, narrative, settings, align_info,
                     rf_period, ppy)


# --- helpers ----------------------------------------------------------------


def _renorm(weights: Mapping[str, float]) -> dict[str, float]:
    s = sum(weights.values())
    return {k: (v / s if s else 0.0) for k, v in weights.items()}


def _look_through(current_weights, holdings_lookup, sector_lookup):
    holdings_by_fund: dict[str, list] = {}
    full_coverage: dict[str, bool] = {}
    sectors: dict[str, str] = {}
    for ticker in current_weights:
        res = holdings_lookup(ticker)
        if res:
            holdings, full = res
            holdings_by_fund[ticker] = list(holdings)
            full_coverage[ticker] = bool(full)
            for h in holdings:
                sym = str(h.get("symbol") or "")
                if not sym or sym in sectors:
                    continue
                sec = h.get("sector") or (sector_lookup(sym) if sector_lookup else None)
                if sec:
                    sectors[sym] = sec
    if not holdings_by_fund:
        return None
    return plt.look_through(current_weights, holdings_by_fund,
                            full_coverage=full_coverage, sector_by_symbol=sectors or None)


def _sml_data(analysis, est, ppy, rf_annual, market_returns):
    if market_returns is None:
        return None
    mu_m_annual = float(np.mean(market_returns)) * ppy
    rows = []
    for r in analysis.asset_rows:
        if r.beta is None:
            continue
        expected = mpt.sml_expected_return(rf_annual, mu_m_annual, r.beta)
        rows.append({"ticker": r.ticker, "beta": r.beta, "mean_annual": r.mean_annual,
                     "sml_expected": expected, "alpha": r.mean_annual - expected})
    port_expected = (mpt.sml_expected_return(rf_annual, mu_m_annual, analysis.beta)
                     if analysis.beta is not None else None)
    return {"rf_annual": rf_annual, "market_proxy": analysis.market_proxy,
            "market_mean_annual": mu_m_annual, "assets": rows,
            "portfolio": {"beta": analysis.beta, "mean_annual": analysis.mean_annual,
                          "sml_expected": port_expected,
                          "alpha": (analysis.mean_annual - port_expected) if port_expected is not None else None},
            "caveat": "CAPM is a model, not an empirical law; α is the historical deviation from the SML."}


def _frontier_points(trace) -> list[dict[str, float]]:
    return [{"std": p.std, "mean": p.mean} for p in trace.points]


def _serialize_parsed(parsed) -> dict[str, Any]:
    return {
        "format": parsed.format,
        "cash_weight": parsed.cash_weight,
        "total_value": parsed.total_value,
        "total_pnl_abs": parsed.total_pnl_abs,
        "total_pnl_pct": parsed.total_pnl_pct,
        "dropped": parsed.dropped,
        "disclosures": parsed.disclosures,
        "positions": [
            {"ticker": p.ticker, "shares": p.shares, "weight": p.weight,
             "price": p.price, "cost_basis": p.cost_basis, "market_value": p.market_value,
             "pnl_abs": p.pnl_abs, "pnl_pct": p.pnl_pct,
             "annualized_since_purchase": p.annualized_since_purchase,
             "is_cash": p.is_cash, "is_short": p.is_short, "flags": p.flags}
            for p in parsed.positions
        ],
    }


def _assemble(parsed, est, analysis, trace, mvp, tangency, eqw, current_port,
              cml, gap, cloud, look, sml, narrative, settings, align_info, rf_period, ppy) -> dict[str, Any]:
    tickers = est.tickers
    result: dict[str, Any] = {
        "ok": True,
        "parsed": _serialize_parsed(parsed),
        "provenance": {
            "window": settings.window, "frequency": est.frequency,
            "observations": est.T, "window_start": est.window_start, "window_end": est.window_end,
            "shrinkage_enabled": est.shrinkage_enabled, "shrinkage_target": est.shrinkage_target,
            "shrinkage_intensity": est.shrinkage_intensity,
            "condition_number": est.condition_number, "condition_number_sample": est.condition_number_sample,
            "n_over_t_half": est.n_over_t_half, "expected_return_mode": est.expected_return_mode,
            "market_proxy": analysis.market_proxy, "market_proxy_source": analysis.market_proxy_source,
            "rf_annual": settings.rf_annual, "allow_shorts": settings.allow_shorts,
            "max_weight": settings.max_weight, "dropped_assets": est.dropped,
        },
        "assets": [
            {"ticker": r.ticker, "weight": r.weight, "mean_annual": r.mean_annual,
             "se_annual": r.se_annual, "sigma_annual": r.sigma_annual,
             "beta": r.beta, "sharpe": r.sharpe}
            for r in analysis.asset_rows
        ],
        "portfolio": {
            "mean_annual": analysis.mean_annual, "std_annual": analysis.std_annual,
            "sharpe": analysis.sharpe, "beta": analysis.beta,
            "hhi": analysis.hhi, "effective_n": analysis.effective_n,
            "point": {"std": analysis.std_annual, "mean": analysis.mean_annual},
        },
        "correlation": {"tickers": tickers, "matrix": analysis.correlation.tolist()},
        "frontier": {"points": _frontier_points(trace), "warnings": trace.warnings},
        "named_portfolios": {
            "current": current_port.to_dict(tickers),
            "mvp": mvp.to_dict(tickers),
            "tangency": tangency.to_dict(tickers),
            "equal_weight": eqw.to_dict(tickers),
        },
        "cml": [{"std": s, "mean": m} for s, m in cml],
        "efficiency_gap": {
            "dominated": gap.dominated, "delta_mu": gap.delta_mu, "delta_sigma": gap.delta_sigma,
            "line": _efficiency_line(gap),
        },
        "sml": sml,
        "look_through": _serialize_lookthrough(look),
        "resampled_cloud": _serialize_cloud(cloud),
        # what-if inputs: the serialized (m, C, rF, βs) the browser recomputes from
        "whatif_inputs": {
            "tickers": tickers, "m": [float(x) for x in est.m],
            "C": est.C.tolist(), "rf_period": rf_period,
            "betas": [r.beta for r in analysis.asset_rows],
            "periods_per_year": ppy,
        },
        "narrative": narrative,
        "disclosures": list(parsed.disclosures) + list(est.warnings),
        "compliance": {
            "whatif": portfolio.WHATIF_DISCLAIMER,
            "portfolio": portfolio.PORTFOLIO_DISCLAIMER,
            "change_list_title": portfolio.CHANGE_LIST_TITLE,
            "tangency_caveat": tangency.note,
        },
    }
    return result


def _efficiency_line(gap) -> str | None:
    if not gap.dominated:
        return None
    if gap.delta_mu and gap.delta_mu > 1e-6:
        return (f"Portfolios existed in the historical sample with the same volatility "
                f"and {gap.delta_mu * 100:.1f} pp higher mean return.")
    if gap.delta_sigma and gap.delta_sigma > 1e-6:
        return (f"Portfolios existed in the historical sample with the same mean return "
                f"and {gap.delta_sigma * 100:.1f} pp lower volatility.")
    return None


def _serialize_lookthrough(look) -> dict[str, Any] | None:
    if look is None:
        return None
    return {
        "exposures": [
            {"symbol": e.symbol, "total_weight": e.total_weight, "sector": e.sector,
             "sources": [{"source": s.source, "weight": s.weight} for s in e.sources],
             "describe": e.describe()}
            for e in look.top(25)
        ],
        "sector_allocation": look.sector_allocation,
        "unmapped_weight": look.unmapped_weight,
        "pairwise_overlap": look.pairwise_overlap,
        "line_item_effective_n": look.line_item_effective_n,
        "look_through_effective_n": look.look_through_effective_n,
        "diversification_gap": look.diversification_gap,
        "coverage": look.coverage,
        "warnings": look.warnings,
    }


def _serialize_cloud(cloud) -> dict[str, Any] | None:
    if cloud is None or not cloud.enabled:
        return {"enabled": False} if cloud is not None else None
    return {
        "enabled": True, "B": cloud.B, "block": cloud.block, "seed": cloud.seed,
        "frontiers": [[{"std": p.std, "mean": p.mean} for p in f.points] for f in cloud.frontiers],
    }
