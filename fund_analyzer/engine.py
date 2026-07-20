"""Facade exposing the flat ``analyze_fund`` contract the GUI is built against.

The GUI (and any other presentation layer) depends only on this one function
and the plain dict it returns — never on the internal dataclasses, the
provider, or yfinance. Keeping the adapter here means the GUI file imports the
engine and nothing else.

Contract (stable):

    analyze_fund(fund_ticker, top_n=10, polite_delay=0.0, progress=None) -> dict

    {
      "fund": str,
      "rows": [(symbol, weight, price, target, upside), ...],  # fractions;
                                                               # price/target/
                                                               # upside may be None
      "blended_upside": float | None,   # rescaled over covered weight
      "coverage": float,                # covered weight as fraction of the fund
      "top_n_weight": float,            # top-N weight as fraction of the fund
    }

Raises :class:`ValueError` (human-readable message) on bad tickers / no
holdings / rate-limit blocks — every expected failure. Genuinely unexpected
exceptions propagate for the caller's broad handler.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable, Sequence

from . import history, paths
from .cache import Cache
from .config import Config, load_config
from .core import (
    FundAnalyzerError,
    FundReport,
    analyze,
    attribute_change,
    compute_overlap,
    delta_driver_text,
    holdings_weight_map,
    normalize_ticker,
    overlap_depth_caveat,
    resolve_holdings,
)
from .providers.base import HoldingsProvider
from .providers.issuer_holdings import IssuerHoldingsProvider
from .providers.yahoo import YahooProvider, YahooTopHoldingsProvider

log = logging.getLogger(__name__)

#: Default quote-fetch pool (Yahoo politeness; see core.MAX_POLITE_WORKERS).
DEFAULT_MAX_WORKERS = 4

_config: Config | None = None


def get_config() -> Config:
    """Load config.json once per process; §8 thresholds applied on first load."""
    global _config
    if _config is None:
        _config = load_config()
        from .core import apply_config_thresholds

        apply_config_thresholds(
            _config.low_coverage_threshold, _config.dispersion_flag_threshold
        )
    return _config


def resolve_fmp_key(config: Config) -> str:
    """FMP key from config or the FMP_API_KEY env var (config wins)."""
    return (config.fmp_api_key or os.getenv("FMP_API_KEY", "")).strip()


def build_fmp_client(config: Config, cache: Cache | None = None):
    """Shared FmpClient (or None when no key) with config TTLs/rate limit."""
    from .providers.fmp import FmpClient

    key = resolve_fmp_key(config)
    if not key:
        return None
    hours = config.signal_ttls_hours or {}

    def _ttl(name: str, default_hours: float) -> float:
        try:
            return float(hours.get(name, default_hours)) * 3600.0
        except (TypeError, ValueError):
            return default_hours * 3600.0

    ttls = {
        "grades": _ttl("grades", 6.0),
        "grades_detail": _ttl("grades", 6.0),
        "insider_stats": _ttl("insider", 12.0),
        "insider_search": _ttl("insider", 12.0),
        "institutional": _ttl("institutional", 24.0),
        "key_metrics": _ttl("fundamentals", 24.0),
        "ratios": _ttl("fundamentals", 24.0),
        "profile": _ttl("fundamentals", 24.0),
    }
    return FmpClient(
        key,
        cache=cache if cache is not None else Cache(),
        rate_limit_per_min=max(1, int(config.fmp_rate_limit)),
        ttls=ttls,
    )


def build_quote_provider(config: Config, cache: Cache | None = None):
    """Quote/targets provider per config.targets_providers (§2 wiring).

    ``["yahoo"]`` (default) → plain YahooProvider — v1/v2 behavior byte-for-
    byte. With ``"fmp"`` listed AND a key configured, FMP serves consensus
    targets over the Yahoo quote; listing both sources enables the ``‡``
    cross-validation flag. No key → silent Yahoo fallback (§9.7).
    """
    store = cache if cache is not None else Cache()
    yahoo = YahooProvider(cache=store)
    if "fmp" in [str(p).lower() for p in config.targets_providers]:
        client = build_fmp_client(config, store)
        if client is not None:
            from .providers.fmp import FmpQuoteProvider

            cross = "yahoo" in [str(p).lower() for p in config.targets_providers]
            return FmpQuoteProvider(client, yahoo, cross_validate=cross)
        log.info("targets chain lists fmp but no key is configured — using Yahoo")
    return yahoo


def build_holdings_chain(
    provider: YahooProvider,
    cache: Cache | None = None,
    provider_names: Sequence[str] | None = None,
) -> list[HoldingsProvider]:
    """Holdings chain per config: issuer full files first, Yahoo top-10 last."""
    names = list(provider_names) if provider_names else ["issuer", "yahoo"]
    chain: list[HoldingsProvider] = []
    store = cache if cache is not None else Cache()
    for name in names:
        if name == "issuer":
            chain.append(IssuerHoldingsProvider(cache=store))
        elif name == "yahoo":
            chain.append(YahooTopHoldingsProvider(provider))
        else:
            log.warning("unknown holdings provider %r in config — skipped", name)
    if not any(isinstance(p, YahooTopHoldingsProvider) for p in chain):
        chain.append(YahooTopHoldingsProvider(provider))  # always a terminal source
    return chain


def analyze_fund(
    fund_ticker: str,
    top_n: int = 10,
    polite_delay: float = 0.0,
    progress: Callable[[int, int, str], None] | None = None,
    depth: dict[str, Any] | None = None,
    max_workers: int | None = None,
    holdings_chain: Sequence[HoldingsProvider] | None = None,
    history_db: str | Path | None = None,
    record_history: bool = True,
    mode: str = "analyst",
) -> dict[str, Any]:
    """Analyze one fund and return the flat presentation-layer dict.

    v1 keys (``fund``, ``rows`` 5-tuples, ``blended_upside``, ``coverage``,
    ``top_n_weight``) are preserved exactly; v2 information arrives as
    ADDITIVE keys only (``rows_ext``, provenance, depth, tail). ``progress``
    fires ``(i, n, symbol)`` as holdings complete — under the concurrent
    fetcher it may be invoked from worker threads (see
    :func:`fund_analyzer.core.fetch_quotes`). All expected failures surface
    as :class:`ValueError` with a user-safe message.
    """
    try:
        config = get_config()
        ticker = normalize_ticker(fund_ticker)
        cache = Cache()
        provider = build_quote_provider(config, cache)
        # Holdings always chain through Yahoo (FMP adapter delegates anyway).
        yahoo = getattr(provider, "_yahoo", provider)
        chain = (
            list(holdings_chain)
            if holdings_chain is not None
            else build_holdings_chain(yahoo, cache, config.holdings_providers)
        )
        report = analyze(
            ticker,
            provider=provider,
            top=top_n,
            delay=polite_delay,
            progress=progress,
            holdings_chain=chain,
            depth=depth if depth is not None else config.depth,
            max_workers=max_workers if max_workers is not None else config.max_workers,
            fetch_implied=(mode == "implied_move"),
        )
    except FundAnalyzerError as exc:
        # NotAFundError / HoldingsUnavailableError / YahooBlockedError / …:
        # all already carry a human-readable message. Normalize the type to
        # the documented ValueError so callers have one thing to catch.
        raise ValueError(str(exc)) from exc

    result = report_to_result(report)
    result["active_mode"] = mode if mode in result["modes"] else "analyst"
    if record_history:
        db = history_db if history_db is not None else paths.history_db_path()
        result["delta"] = snapshot_and_delta(result, db)
    else:
        result["delta"] = None
    return result


def compare_funds(
    fund_a: str,
    fund_b: str,
    holdings_chain: Sequence[HoldingsProvider] | None = None,
) -> dict[str, Any]:
    """Weighted-overlap comparison of exactly two funds (§2).

    Uses each fund's COMPLETE holdings list from the chain (issuer full
    files preferred; Yahoo top-10 fallback) — no quote fetches, so this is
    cheap. Expected failures surface as :class:`ValueError`.
    """
    try:
        ticker_a = normalize_ticker(fund_a)
        ticker_b = normalize_ticker(fund_b)
        if ticker_a == ticker_b:
            raise FundAnalyzerError("Enter two different fund tickers to compare.")
        cache = Cache()
        provider = YahooProvider(cache=cache)
        chain = (
            list(holdings_chain)
            if holdings_chain is not None
            else build_holdings_chain(provider, cache)
        )
        warnings: list[str] = []
        result_a = resolve_holdings(ticker_a, provider, chain, warnings)
        result_b = resolve_holdings(ticker_b, provider, chain, warnings)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    overlap = compute_overlap(
        ticker_a,
        holdings_weight_map(result_a.holdings),
        ticker_b,
        holdings_weight_map(result_b.holdings),
    )
    caveat = overlap_depth_caveat(result_a.full, result_b.full, ticker_a, ticker_b)
    return {
        "fund_a": ticker_a,
        "fund_b": ticker_b,
        "weighted_overlap": overlap.weighted_overlap,
        "n_shared": overlap.n_shared,
        "shared": [
            (s.symbol, s.weight_a, s.weight_b, s.contribution) for s in overlap.shared
        ],
        "weight_a": overlap.weight_a,
        "weight_b": overlap.weight_b,
        "source_a": result_a.source,
        "source_b": result_b.source,
        "full_a": result_a.full,
        "full_b": result_b.full,
        "as_of_a": result_a.as_of,
        "as_of_b": result_b.as_of,
        "depth_caveat": caveat,
        "warnings": warnings,
        "methodology_note": (
            "Symbols matched after dot/dash canonicalization; distinct share "
            "classes (e.g. GOOG vs GOOGL) are separate lines; ADR/home-listing "
            "unification is not attempted."
        ),
    }


# Re-exported for the GUI (engine-only import rule): HTML report writer.
from .htmlreport import default_report_name, write_html_report  # noqa: E402


def list_history_funds(db: str | Path | None = None) -> list[str]:
    """Funds with stored snapshots (GUI History tab; engine-only import rule)."""
    return history.list_funds(db if db is not None else paths.history_db_path())


def history_runs(fund: str, db: str | Path | None = None) -> list[dict[str, Any]]:
    """All snapshots for one fund as plain dicts, oldest first."""
    runs = history.runs_for_fund(
        db if db is not None else paths.history_db_path(), fund
    )
    return [
        {
            "id": r.id,
            "ts_utc": r.ts_utc,
            "blended_upside": r.blended_upside,
            "coverage": r.coverage,
            "top_n_weight": r.top_n_weight,
            "depth_desc": r.depth_desc,
            "holdings_as_of": r.holdings_as_of,
            "hhi": r.hhi,
            "effective_n": r.effective_n,
        }
        for r in runs
    ]


def snapshot_and_delta(
    result: dict[str, Any], db: str | Path
) -> dict[str, Any] | None:
    """Compare against the prior snapshot, then record this run (§3.3/§3.4).

    Runs inside whichever thread performed the analysis (the GUI worker or
    the CLI main thread) — :mod:`fund_analyzer.history` opens per-thread
    connections. Never raises; history problems reduce to a logged warning.
    Returns the delta dict (or None when there is no comparable prior run).
    """
    delta: dict[str, Any] | None = None
    try:
        prev = history.latest_run(db, result["fund"])
        if prev is not None:
            prev_holdings = history.run_holdings(db, prev.id)
            attribution = attribute_change(
                [(h["symbol"], h["weight"], h["price"], h["target"]) for h in prev_holdings],
                [
                    (r["symbol"], r["weight"], r["price"], r["target"])
                    for r in result.get("rows_ext", [])
                ],
            )
            delta = {
                "prev_ts": prev.ts_utc,
                "prev_blended": prev.blended_upside,
                "curr_blended": result.get("blended_upside"),
            }
            if attribution is not None:
                delta.update(
                    {
                        "total": attribution.total,
                        "target_effect": attribution.target_effect,
                        "price_effect": attribution.price_effect,
                        "residual": attribution.residual,
                        "n_common": attribution.n_common,
                        "driver": delta_driver_text(attribution),
                    }
                )
    except Exception:
        log.warning("delta computation failed", exc_info=True)
        delta = None
    history.record_run(db, result)  # never raises
    return delta


def report_to_result(report: FundReport) -> dict[str, Any]:
    """Flatten a :class:`FundReport` into the stable result dict."""
    rows = [
        (
            r.holding.symbol,
            r.holding.weight,
            r.quote.price,
            r.quote.target,
            r.quote.upside,
        )
        for r in report.rows
    ]
    rows_ext = [
        {
            "symbol": r.holding.symbol,
            "name": r.holding.name,
            "weight": r.holding.weight,
            "sector": r.holding.sector or r.quote.sector,
            "asset_class": r.holding.asset_class,
            "price": r.quote.price,
            "target": r.quote.target,
            "target_low": r.quote.target_low,
            "target_high": r.quote.target_high,
            "upside": r.quote.upside,
            "n_analysts": r.quote.n_analysts,
            "flags": list(r.quote.flags),
            "quote_type": r.quote.quote_type,
            "in_blend": r.in_blend,
            "trailing_pe": r.quote.trailing_pe,
            "forward_pe": r.quote.forward_pe,
            "dispersion": r.quote.dispersion,
            "error": r.quote.error,
        }
        for r in report.rows
    ]
    return {
        # v1 contract — never rename or remove
        "fund": report.fund,
        "rows": rows,
        "blended_upside": report.blended_upside,
        "coverage": report.covered_weight,
        "top_n_weight": report.top_n_weight,
        # v2 additive keys
        "rows_ext": rows_ext,
        "holdings_as_of": report.holdings_as_of,
        "holdings_source": report.holdings_source,
        "holdings_full": report.holdings_full,
        "total_holdings_count": report.total_holdings_count,
        "total_weight": report.total_weight,
        "unanalyzed_tail": report.unanalyzed_tail,
        "depth_desc": report.depth_desc,
        "warnings": list(report.warnings),
        "blended_low": report.blended_low,
        "blended_high": report.blended_high,
        "target_stats_used": list(report.target_stats_used),
        "hhi": report.hhi,
        "effective_n": report.effective_n,
        "effective_n_basis": report.effective_n_basis,
        # §5: one entry per computed mode — never averaged across keys.
        "modes": {
            key: {
                "key": m.key,
                "directional": m.directional,
                "per_holding": dict(m.per_holding),
                "blended": m.blended,
                "covered_weight": m.covered_weight,
                "caveat": m.caveat,
                "extra": dict(m.extra),
            }
            for key, m in report.modes.items()
        },
        "fund_implied_move": (
            {"move": report.fund_implied_move[0], "expiry": report.fund_implied_move[1]}
            if report.fund_implied_move is not None
            else None
        ),
    }
