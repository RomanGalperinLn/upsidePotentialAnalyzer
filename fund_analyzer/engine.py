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

# --- v3 signals orchestration (§4) ------------------------------------------

#: Endpoint calls per symbol for a full signal fetch (upper bound; cache hits
#: reduce the real count). grades + insider + institutional + fundamentals(3)
#: + quote-for-momentum.
CALLS_PER_SYMBOL_BASE = 6
CALLS_PER_SYMBOL_MOMENTUM = 2  # quote + price-target ride on one method

SIGNALS_UNAVAILABLE_NO_KEY = (
    "Signals unavailable — signals_provider is set to 'fmp' but no FMP key is "
    "configured (fmp_api_key in config.json or the FMP_API_KEY environment "
    "variable). Set signals_provider to 'auto' or 'yahoo' to use the free "
    "key-less source instead."
)


def build_signals_client(config: Config, cache: Cache | None = None):
    """Pick the signals source per config (§7): FMP, free Yahoo, or auto.

    ``auto`` (default) uses FMP when a key is configured — its data is richer
    and includes TipRanks-partnership fields — and otherwise falls back to
    the key-free yfinance-backed provider so every v3 feature works out of
    the box. Returns None only when 'fmp' is demanded without a key.
    """
    mode = str(getattr(config, "signals_provider", "auto") or "auto").lower()
    store = cache if cache is not None else Cache()
    if mode in ("auto", "fmp"):
        client = build_fmp_client(config, store)
        if client is not None:
            return client
        if mode == "fmp":
            return None  # explicitly demanded FMP, no key → honest failure
    from .providers.yahoo_signals import YahooSignalsProvider

    hours = config.signal_ttls_hours or {}

    def _ttl(name: str, default_hours: float) -> float:
        try:
            return float(hours.get(name, default_hours)) * 3600.0
        except (TypeError, ValueError):
            return default_hours * 3600.0

    return YahooSignalsProvider(
        cache=store,
        ttls={
            "grades": _ttl("grades", 6.0),
            "insider": _ttl("insider", 12.0),
            "institutional": _ttl("institutional", 24.0),
            "fundamentals": _ttl("fundamentals", 24.0),
        },
    )


def _client_source(client: Any) -> str:
    """Human label for whichever signals source is in use (§6 disclosure)."""
    return getattr(client, "source_name", "Financial Modeling Prep (API key)")


def _is_metered(client: Any) -> bool:
    """True when the source meters credits (FMP) — drives the cost governor."""
    return bool(getattr(client, "metered", True))


def estimate_signal_calls(n_symbols: int, enable_momentum: bool) -> int:
    """Upper-bound FMP call count for a signal fetch (§ cost governor)."""
    per = CALLS_PER_SYMBOL_BASE + (CALLS_PER_SYMBOL_MOMENTUM if enable_momentum else 0)
    return n_symbols * per


def _fetch_signal_bundles(
    rows_meta: list[dict[str, Any]],
    client: Any,
    config: Config,
    progress: Callable[[int, int, str], None] | None,
    include_quote: bool,
) -> tuple[list[dict[str, Any]], list[Exception]]:
    """Shared per-symbol FMP fetch (Signals panel + screener). Thread-safe."""
    from concurrent.futures import ThreadPoolExecutor
    import threading as _threading

    from .providers.fmp import FmpAuthError, FmpQuotaError

    lock = _threading.Lock()
    completed = 0
    fatal: list[Exception] = []

    def fetch_one(row: dict[str, Any]) -> dict[str, Any]:
        nonlocal completed
        symbol = row["symbol"]
        bundle: dict[str, Any] = {
            "symbol": symbol,
            "weight": row.get("weight"),
            "upside": row.get("upside"),
            "price": row.get("price"),
            "price_avg_200": None,
            "grades": None,
            "insider": None,
            "institutional": None,
            "fundamentals": None,
            "market_cap": None,
        }
        try:
            bundle["grades"] = client.get_analyst_grades(symbol)
            bundle["insider"] = client.get_insider_stats(symbol)
            bundle["institutional"] = client.get_institutional(symbol)
            bundle["fundamentals"] = client.get_fundamentals(symbol)
            if include_quote:
                quote = client.get_quote(symbol)
                if quote:
                    bundle["price_avg_200"] = quote.get("price_avg_200")
                    bundle["market_cap"] = quote.get("market_cap")
                    if bundle["price"] is None:
                        bundle["price"] = quote.get("price")
                    if bundle["upside"] is None:
                        price = bundle["price"]
                        target = quote.get("target_median") or quote.get("target_mean")
                        if price and target and price > 0:
                            bundle["upside"] = target / price - 1.0
        except (FmpAuthError, FmpQuotaError) as exc:
            with lock:
                fatal.append(exc)
        except Exception:  # per-symbol trouble → n/a components (§1.4)
            log.debug("signal fetch failed for %s", symbol, exc_info=True)
        with lock:
            completed += 1
            count = completed
        if progress is not None:
            try:
                progress(count, len(rows_meta), symbol)
            except Exception:
                log.debug("progress callback raised", exc_info=True)
        return bundle

    with ThreadPoolExecutor(max_workers=max(1, min(4, config.max_workers))) as pool:
        bundles = list(pool.map(fetch_one, rows_meta))
    return bundles, fatal


def run_screen(
    funds: Sequence[str],
    criteria: Sequence[Any],
    match: str = "all",
    sort: str = "composite",
    progress: Callable[[int, int, str], None] | None = None,
    confirm_over_budget: bool = False,
    client: Any | None = None,
    holdings_chain: Sequence[HoldingsProvider] | None = None,
) -> dict[str, Any]:
    """Cross-fund screener (§5): deduped union, signals, predicates, sort.

    Universe = union of the selected funds' holdings (full issuer files where
    available), deduped by canonical symbol with fund-membership annotation.
    The cost governor estimates FMP calls BEFORE fetching and requires
    confirmation past ``fmp_call_budget``. Expected failures → ValueError.
    """
    from .core import (
        SIGNALS_CAVEAT,
        apply_screen,
        build_universe,
        normalize_ticker,
        resolve_holdings,
        score_holdings,
        sort_universe,
    )

    config = get_config()
    if client is None:
        client = build_signals_client(config)
    if client is None or not client.available():
        raise ValueError(SIGNALS_UNAVAILABLE_NO_KEY)

    try:
        tickers = [normalize_ticker(f) for f in funds]
        if len(tickers) < 1:
            raise FundAnalyzerError("Select at least one fund to screen.")
        cache = Cache()
        provider = YahooProvider(cache=cache)
        chain = (
            list(holdings_chain)
            if holdings_chain is not None
            else build_holdings_chain(provider, cache, config.holdings_providers)
        )
        warnings: list[str] = []
        fund_holdings = {
            t: resolve_holdings(t, provider, chain, warnings).holdings for t in tickers
        }
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    universe = build_universe(fund_holdings)
    estimate = estimate_signal_calls(len(universe), enable_momentum=True)
    if _is_metered(client) and estimate > config.fmp_call_budget and not confirm_over_budget:
        return {
            "available": False,
            "over_budget": True,
            "estimated_calls": estimate,
            "budget": config.fmp_call_budget,
            "universe_size": len(universe),
            "reason": (
                f"Screening {len(universe)} unique holdings ≈ {estimate} FMP "
                f"calls, above the budget of {config.fmp_call_budget} — confirm "
                "to proceed (cache hits will reduce the real count)."
            ),
        }

    rows_meta = [
        {"symbol": r.symbol, "weight": r.aggregate_weight} for r in universe
    ]
    bundles, fatal = _fetch_signal_bundles(
        rows_meta, client, config, progress, include_quote=True
    )
    if fatal:
        return {"available": False, "reason": str(fatal[0])}

    scores, _rollup = score_holdings(
        bundles, config.signal_weights, config.enable_momentum
    )
    bundle_by_symbol = {b["symbol"]: b for b in bundles}
    for row in universe:
        bundle = bundle_by_symbol.get(row.symbol, {})
        score = scores.get(row.symbol)
        components = {c.key: c.score for c in score.components} if score else {}
        fundamentals_score = components.get("fundamentals")
        row.data = {
            "upside": bundle.get("upside"),
            "composite": score.composite if score else None,
            "percentile": score.percentile if score else None,
            "analyst": components.get("analyst"),
            "insider": components.get("insider"),
            "institutional": components.get("institutional"),
            "fundamentals": fundamentals_score,
            "momentum": components.get("momentum"),
            "sector": (bundle.get("fundamentals") or {}).get("sector"),
            "market_cap": bundle.get("market_cap"),
            "dispersion": None,  # populated only for analyzed funds (v2 data)
        }

    filtered = apply_screen(universe, criteria, match)
    ordered = sort_universe(filtered, sort)
    return {
        "available": True,
        "funds": tickers,
        "universe_size": len(universe),
        "matched": len(ordered),
        "warnings": warnings,
        "caveat": SIGNALS_CAVEAT,
        "weights": dict(config.signal_weights),
        "actual_calls": client.call_count,
        "source": _client_source(client),
        "metered": _is_metered(client),
        "rows": [
            {
                "symbol": r.symbol,
                "funds": [f for f, _w in r.memberships],
                "memberships": list(r.memberships),
                "aggregate_weight": r.aggregate_weight,
                **r.data,
                "breakdown": (
                    {
                        "weights_used": scores[r.symbol].weights_used,
                        "components": [
                            {"key": c.key, "score": c.score, "available": c.available}
                            for c in scores[r.symbol].components
                        ],
                    }
                    if r.symbol in scores
                    else None
                ),
            }
            for r in ordered
        ],
    }


def estimate_report_calls(n_holdings: int, n_benchmarks: int) -> int:
    """Upper-bound market-data calls for a full report (§2 cost governor).

    Per holding: history + fundamentals + dividends (3). Per benchmark:
    history + meta (2). Plus the fund's own history, meta and dividends.
    Cache hits reduce the real count; this is the pre-flight worst case.
    """
    return n_holdings * 3 + n_benchmarks * 2 + 3


def generate_report(
    fund: str,
    benchmarks: Sequence[str] | None = None,
    window: str | None = None,
    include_signals: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    confirm_over_budget: bool = False,
    top_n: int = 10,
    depth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch everything a research report needs and build it (§14).

    Returns ``{"available": True, "html": str, "data": dict, "calls": int}``
    or ``{"available": False, "reason": ..., "over_budget": bool}``. All
    network access happens here; :mod:`fund_analyzer.report.builder` stays
    pure. Expected failures surface as :class:`ValueError`.
    """
    import datetime as _dt

    from .benchmarks import select_benchmarks
    from .providers.marketdata import MarketDataProvider
    from .report import builder

    config = get_config()
    window = window or str(getattr(config, "perf_window", "1Y"))
    cache = Cache()
    market = MarketDataProvider(cache=cache)

    steps: list[str] = []
    completed = {"n": 0}

    def step(label: str) -> None:
        completed["n"] += 1
        if progress is not None:
            try:
                progress(completed["n"], max(len(steps), completed["n"]), label)
            except Exception:
                log.debug("report progress callback raised", exc_info=True)

    try:
        ticker = normalize_ticker(fund)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    # 1. Core analysis (holdings + upside) — reuses the whole v1/v2 pipeline.
    step(f"Analyzing {ticker} holdings")
    analysis = analyze_fund(
        ticker, top_n=top_n, depth=depth, max_workers=config.max_workers
    )
    rows_ext = [
        r for r in analysis.get("rows_ext", [])
        if r.get("symbol") and "non-equity" not in (r.get("flags") or [])
    ]

    # 2. Fund metadata drives benchmark selection.
    step("Fetching fund metadata")
    meta = market.get_fund_meta(ticker) or {}
    override = benchmarks or _configured_benchmarks(config, ticker)
    selected = select_benchmarks(ticker, meta, override=override)

    estimate = estimate_report_calls(len(rows_ext), len(selected))
    if estimate > config.fmp_call_budget and not confirm_over_budget:
        return {
            "available": False,
            "over_budget": True,
            "estimated_calls": estimate,
            "budget": config.fmp_call_budget,
            "reason": (
                f"A full report for {ticker} needs roughly {estimate} data "
                f"requests (>{config.fmp_call_budget} budget) — confirm to "
                "proceed. Cached data reduces the real count."
            ),
        }

    # 3. Price history: fund, benchmarks, and every analyzed holding.
    history: dict[str, Any] = {}
    step(f"Fetching {ticker} price history")
    fund_history = market.get_price_history(ticker)
    if fund_history:
        history[ticker] = fund_history
    benchmark_meta: dict[str, Any] = {}
    for benchmark in selected:
        step(f"Fetching {benchmark.symbol} history")
        series = market.get_price_history(benchmark.symbol)
        if series:
            history[benchmark.symbol] = series
        benchmark_meta[benchmark.symbol] = market.get_fund_meta(benchmark.symbol) or {}

    holding_history: dict[str, Any] = {}
    fundamentals: dict[str, Any] = {}
    dividends: dict[str, Any] = {}

    def fetch_holding(row: dict[str, Any]) -> tuple[str, Any, Any, Any]:
        symbol = row["symbol"]
        return (
            symbol,
            market.get_price_history(symbol, period="2y"),
            market.get_fundamentals(symbol),
            market.get_dividends(symbol, price=row.get("price")),
        )

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=max(1, min(4, config.max_workers))) as pool:
        for symbol, series, fundamental, dividend in pool.map(fetch_holding, rows_ext):
            step(f"Fetching {symbol}")
            if series:
                holding_history[symbol] = series
            if fundamental:
                fundamentals[symbol] = fundamental
            if dividend:
                dividends[symbol] = dividend

    step("Fetching fund distributions")
    fund_dividends = market.get_dividends(ticker)
    if fund_dividends:
        dividends[ticker] = fund_dividends

    # 4. Benchmark-level weighted fundamentals, for the fund-vs-benchmark table.
    benchmark_fundamentals: dict[str, Any] = {}
    primary = selected[0].symbol if selected else None
    if primary:
        step(f"Fetching {primary} fundamentals")
        benchmark_fundamentals[primary] = market.get_fundamentals(primary) or {}

    # 5. Signals (v3) — optional, uses its own source and cost rules.
    signals: dict[str, Any] = {"available": False, "reason": "Signals not requested."}
    if include_signals:
        step("Scoring signals")
        try:
            signals = fetch_signals(analysis, confirm_over_budget=True)
        except Exception:
            log.debug("signals unavailable for report", exc_info=True)
            signals = {"available": False, "reason": "Signal data unavailable."}

    bundle = {
        "fund": ticker,
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "analysis": analysis,
        "signals": signals,
        "fund_meta": meta,
        "benchmarks": selected,
        "history": history,
        "holding_history": holding_history,
        "fundamentals": fundamentals,
        "dividends": dividends,
        "benchmark_meta": benchmark_meta,
        "benchmark_fundamentals": benchmark_fundamentals,
        "config": {
            "perf_window": window,
            "return_frequency": getattr(config, "return_frequency", "weekly"),
            "risk_free_annual": getattr(config, "risk_free_annual", 0.04),
            "var_horizon_days": getattr(config, "var_horizon_days", 5),
            "chart_dpi": getattr(config, "chart_dpi", 150),
        },
    }
    step("Building report")
    data = builder.compute_report(bundle)
    sections = getattr(config, "report_sections", None) or None
    html_text = builder.render_html(data, sections)
    return {
        "available": True,
        "html": html_text,
        "data": data,
        "calls": market.call_count,
        "fund": ticker,
    }


def _configured_benchmarks(config: Config, ticker: str) -> list[str] | None:
    """Per-fund or global benchmark override from config (§3.2)."""
    configured = getattr(config, "benchmarks", None)
    if not configured:
        return None
    if isinstance(configured, dict):
        entry = configured.get(ticker) or configured.get("*")
        return [str(s) for s in entry] if entry else None
    if isinstance(configured, list):
        return [str(s) for s in configured]
    return None


def default_report_filename(fund: str) -> str:
    """``{FUND}_{YYYY-MM-DD}_report.html`` (§14.1)."""
    import datetime as _dt

    return f"{fund}_{_dt.date.today().isoformat()}_report.html"


def screen_criteria_from_simple(
    insider_buying: bool = False,
    inst_rising: bool = False,
    upside_min_pct: str | float | None = None,
    percentile_min: str | float | None = None,
    include_na: bool = False,
) -> list[Any]:
    """Build Criterion objects from the GUI's simple controls (§5.2)."""
    from .core import Criterion

    criteria: list[Any] = []
    if insider_buying:
        criteria.append(Criterion("insider", ">", 0.0, include_na))
    if inst_rising:
        criteria.append(Criterion("institutional", ">", 0.0, include_na))
    if upside_min_pct not in (None, ""):
        criteria.append(
            Criterion("upside", ">=", float(upside_min_pct) / 100.0, include_na)
        )
    if percentile_min not in (None, ""):
        criteria.append(
            Criterion("percentile", ">=", float(percentile_min), include_na)
        )
    return criteria


def save_screen(screen: dict[str, Any]) -> None:
    """Persist a named screen into config.json saved_screens (§5.3)."""
    from .config import save_saved_screens

    config = get_config()
    screens = [s for s in config.saved_screens if s.get("name") != screen.get("name")]
    screens.append(screen)
    config.saved_screens = screens
    save_saved_screens(screens)


def load_screen(name: str) -> dict[str, Any] | None:
    """Fetch a saved screen by name (None when absent)."""
    for screen in get_config().saved_screens:
        if isinstance(screen, dict) and screen.get("name") == name:
            return screen
    return None


def fetch_signals(
    result: dict[str, Any],
    progress: Callable[[int, int, str], None] | None = None,
    history_db: str | Path | None = None,
    confirm_over_budget: bool = False,
    client: Any | None = None,
) -> dict[str, Any]:
    """Fetch FMP signals for an analysis result and score them (§4).

    Lazy by design — only called when the Signals panel / screener asks.
    Returns a dict with ``available`` False and a human ``reason`` when FMP
    is unconfigured, over budget (without ``confirm_over_budget``), or
    auth/quota-blocked; v1/v2 results are never touched (§9.7). Concurrent
    over the bounded pool; every symbol failure degrades to n/a (§1.4).
    """
    from .core import SIGNALS_CAVEAT, score_holdings

    config = get_config()
    if client is None:
        client = build_signals_client(config)
    if client is None or not client.available():
        return {"available": False, "reason": SIGNALS_UNAVAILABLE_NO_KEY}

    rows_ext = [
        r
        for r in result.get("rows_ext", [])
        if "non-equity" not in (r.get("flags") or []) and r.get("symbol")
    ]
    estimate = estimate_signal_calls(len(rows_ext), config.enable_momentum)
    # Cost governor applies only to metered sources; the free Yahoo source
    # consumes no credits, so gating it would be theatre.
    if _is_metered(client) and estimate > config.fmp_call_budget and not confirm_over_budget:
        return {
            "available": False,
            "over_budget": True,
            "estimated_calls": estimate,
            "budget": config.fmp_call_budget,
            "reason": (
                f"Estimated {estimate} FMP calls exceeds the budget of "
                f"{config.fmp_call_budget} (fmp_call_budget in config.json) — "
                "confirm to proceed."
            ),
        }

    bundles, fatal = _fetch_signal_bundles(
        rows_ext, client, config, progress, include_quote=config.enable_momentum
    )
    if fatal:
        return {"available": False, "reason": str(fatal[0])}

    scores, rollup = score_holdings(
        bundles, config.signal_weights, config.enable_momentum
    )
    scores_dict = {
        symbol: {
            "symbol": symbol,
            "composite": s.composite,
            "percentile": s.percentile,
            "weights_used": s.weights_used,
            "weights_configured": s.weights_configured,
            "components": [
                {
                    "key": c.key,
                    "score": c.score,
                    "available": c.available,
                    "raw": c.raw,
                    "note": c.note,
                }
                for c in s.components
            ],
        }
        for symbol, s in scores.items()
    }
    rollup_dict = {
        "avg_percentile": rollup.avg_percentile,
        "avg_composite": rollup.avg_composite,
        "covered_weight": rollup.covered_weight,
        "n_scored": rollup.n_scored,
        "insider_buying_count": rollup.insider_buying_count,
        "institutional_rising_count": rollup.institutional_rising_count,
        "bullish_consensus_count": rollup.bullish_consensus_count,
        "caveat": rollup.caveat,
    }
    db = history_db if history_db is not None else paths.history_db_path()
    history.attach_signals(db, result.get("run_id"), scores_dict, rollup_dict)
    return {
        "available": True,
        "scores": scores_dict,
        "rollup": rollup_dict,
        "caveat": SIGNALS_CAVEAT,
        "weights": dict(config.signal_weights),
        "momentum_enabled": config.enable_momentum,
        "actual_calls": client.call_count,
        "source": _client_source(client),  # §6: always disclose the source
        "metered": _is_metered(client),
    }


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
    result["run_id"] = None  # filled below; lets signals attach later (§4.4)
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
    result["run_id"] = history.record_run(db, result)  # never raises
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
