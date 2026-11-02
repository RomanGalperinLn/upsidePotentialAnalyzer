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
    HoldingsUnavailableError,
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


def resolve_twelvedata_key(config: Config) -> str:
    """Twelve Data key from config or the TWELVEDATA_API_KEY env var (config wins)."""
    return (getattr(config, "twelvedata_api_key", "") or
            os.getenv("TWELVEDATA_API_KEY", "")).strip()


def build_twelvedata_client(config: Config, cache: Cache | None = None):
    """Shared TwelveDataClient, or None when no key is configured (§1.2).

    Registers the key with the log-redaction filter so it can never surface in a
    log or error, then hands it its OWN credit budget and per-minute ceiling from
    config — independent of FMP's counters (§2.2)."""
    from .providers.twelvedata import TwelveDataClient
    from .security import register_secret

    key = resolve_twelvedata_key(config)
    if not key:
        return None
    register_secret(key)
    return TwelveDataClient(
        key,
        cache=cache if cache is not None else Cache(),
        rate_limit_per_min=max(1, int(getattr(config, "twelvedata_rate_limit_per_min", 8))),
        daily_credit_budget=max(0, int(getattr(config, "twelvedata_daily_credit_budget", 800))),
    )


def build_fmp_client(config: Config, cache: Cache | None = None):
    """Shared FmpClient (or None when no key) with config TTLs/rate limit."""
    from .providers.fmp import FmpClient
    from .security import register_secret

    key = resolve_fmp_key(config)
    if not key:
        return None
    register_secret(key)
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
    yahoo = YahooProvider(cache=store,
                          min_holdings=int(getattr(config, "yahoo_top_holdings_min", 5)))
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
    except HoldingsUnavailableError:
        # Already a ValueError subclass, so the documented contract holds —
        # but the TYPE must survive: benchmark_debug degrades to a
        # registry/category-only resolution on exactly this error, and the
        # old blanket re-wrap erased it (audit F-1: VBTLX/WCMIX could never
        # reach the resolver even though the registry knew their benchmarks).
        raise
    except FundAnalyzerError as exc:
        # NotAFundError / YahooBlockedError / …: all already carry a
        # human-readable message. Normalize the type to the documented
        # ValueError so callers have one thing to catch.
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


def estimate_report_calls(n_holdings: int, n_benchmarks: int, n_candidates: int = 0) -> int:
    """Upper-bound data requests for a report (§2 cost governor).

    After the v4.1 scope reduction the report fetches no per-holding market
    data — holdings still cost one quote each inside the analyze pipeline, and
    the report adds the fund's history + meta (2) and each benchmark's
    history + meta (2 each). Benchmark resolution's Layer-3 empirical validation
    fetches up to ``n_candidates`` candidate histories (one each, and they
    overlap the selected benchmarks and cache). Cache hits reduce the real
    count; this is the pre-flight worst case.
    """
    return n_holdings + n_benchmarks * 2 + n_candidates + 2


def generate_report(
    fund: str,
    benchmarks: Sequence[str] | None = None,
    window: str | None = None,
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

    from . import benchmark as bench
    from .analytics import to_returns, window_slice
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

    # 2. Fund metadata + holdings drive the four-layer benchmark resolution.
    step("Fetching fund metadata")
    meta = market.get_fund_meta(ticker) or {}
    override = benchmarks or _configured_benchmarks(config, ticker)
    resolver_cfg = bench.ResolverConfig.from_config(config)
    val_window = str(getattr(config, "validation_window", "3y"))

    # Metadata-only pass first: sizes the Layer-3 candidate pool so the cost
    # governor can account for the candidate-history fetches before any run.
    meta_only = bench.resolve(ticker, meta, holdings=rows_ext, override=override,
                              config=resolver_cfg, returns_fetcher=None)
    pool, _pi = bench.build_candidate_pool(
        ticker, meta_only.primary, meta_only.stated, meta_only.region,
        meta_only.tier, meta_only.style, resolver_cfg.matrix, resolver_cfg.family)
    # +len(rows_ext) for the v7 per-holding attribution history fetches (cached).
    estimate = estimate_report_calls(len(rows_ext), 3, len(pool)) + len(rows_ext)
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

    # Price-history cache shared by Layer-3 validation and the report itself, so
    # candidate histories fetched for validation are reused, not re-requested.
    price_cache: dict[str, Any] = {}

    def _prices(symbol: str) -> dict[str, Any]:
        if symbol not in price_cache:
            price_cache[symbol] = market.get_price_history(symbol) or {}
        return price_cache[symbol]

    def _returns(symbol: str):
        series = (_prices(symbol) or {}).get("total_return")
        if series is None or len(series) < 2:
            return None
        return to_returns(window_slice(series, val_window), "weekly")

    # 3. Resolve + empirically validate against the fund's own returns (Layer 3).
    step("Resolving & validating benchmark")
    resolution = bench.resolve(ticker, meta, holdings=rows_ext, override=override,
                               config=resolver_cfg, returns_fetcher=_returns)
    selected = resolution.benchmarks(max_benchmarks=3)

    # Price history: fund + the selected benchmarks (reusing the cache).
    history: dict[str, Any] = {}
    fund_history = _prices(ticker)
    if fund_history:
        history[ticker] = fund_history
    benchmark_meta: dict[str, Any] = {}
    for benchmark in selected:
        step(f"Fetching {benchmark.symbol} history")
        series = _prices(benchmark.symbol)
        if series:
            history[benchmark.symbol] = series
        benchmark_meta[benchmark.symbol] = market.get_fund_meta(benchmark.symbol) or {}

    # v4.1 scope reduction: the report no longer shows dividends,
    # fundamentals, per-holding beta, correlation, technicals, or signals, so
    # none of the per-holding market-data fetching those needed happens here.
    # The report's incremental data is just fund + benchmark price history and
    # metadata; holdings data comes from the analyze_fund pipeline above.
    # v7: return attribution over the configured window (adds the per-holding
    # contribution column + the report's attribution panel). Reuses the market
    # provider and the pure attribution math; histories are cached.
    from . import attribution as _attrib
    from .analytics import period_return as _period_return

    attr_window = str(getattr(config, "attribution_window", "1Y"))
    returns_by_symbol: dict[str, float | None] = {}
    price_series: dict[str, Any] = {}          # captured for the §4A bubble map
    for r in rows_ext:
        sym = r.get("symbol")
        if not sym or "non-equity" in (r.get("flags") or []) or (r.get("weight") or 0) <= 0:
            continue
        step(f"Attribution: {sym}")
        ser = (market.get_price_history(sym) or {}).get("total_return")
        price_series[sym] = ser
        ret = _period_return(ser, attr_window) if ser is not None else None
        returns_by_symbol[sym] = ret
        r["contribution"] = (float(r["weight"]) * ret) if (ret is not None and r.get("weight") is not None) else None
    _fund_ser = (history.get(ticker) or {}).get("total_return")
    _fund_win_ret = _period_return(_fund_ser, attr_window) if _fund_ser is not None else None
    attribution_data = _attrib.compute_attribution(
        rows_ext, returns_by_symbol, window=attr_window, fund_window_return=_fund_win_ret).to_dict(n=5)

    # --- §4A CIO-class visual analytics (compose already-fetched data) --------
    from . import visual_analytics as _va

    freq = str(getattr(config, "return_frequency", "weekly"))
    bubble_window = str(getattr(config, "bubble_window", "") or attr_window)
    try:
        active_data = fund_active_weights(ticker, analysis=analysis)
    except Exception:  # noqa: BLE001 — the panel is best-effort, never breaks the report
        active_data = None
        log.debug("active-weights unavailable for report", exc_info=True)
    bubble = _va.compute_bubble_map(
        rows_ext, {s: p for s, p in price_series.items() if p is not None}, _fund_ser,
        window=bubble_window, frequency=freq, min_obs=int(getattr(config, "portfolio_min_obs", 52) // 2 or 20),
        top_n=int(getattr(config, "bubble_top_n", 30)), y_axis="return").to_dict()
    # quality matrix only when the v3 composite is available (§2.2 / §4A.2)
    composite_by_symbol: dict[str, float] = {}
    if resolve_fmp_key(config):
        try:
            sig = fetch_signals(analysis, confirm_over_budget=True)
            if sig.get("available"):
                composite_by_symbol = {s: v["percentile"] for s, v in (sig.get("scores") or {}).items()
                                       if v.get("percentile") is not None}
        except Exception:  # noqa: BLE001
            log.debug("signals unavailable for report matrix", exc_info=True)
    risk_by_symbol = {p["symbol"]: p.get("volatility") for p in bubble["points"]}
    matrix = _va.compute_quality_matrix(
        rows_ext, composite_by_symbol or None, risk_by_symbol,
        risk_axis=str(getattr(config, "matrix_risk_axis", "vol")),
        signals_available=bool(composite_by_symbol)).to_dict()

    # --- turnover & weight-drift (§5): stored snapshots → active/passive -------
    # analyze_fund above already banked this run (record_history=True), so the
    # DB's newest snapshot reflects the reported holdings.
    from . import turnover_engine as _te

    step("Holdings changes & turnover")
    turnover_block: dict[str, Any] | None = None
    try:
        db_path = paths.history_db_path()
        block = _te.compute_turnover_block(
            ticker, db=db_path, market=market, config=config,
            reported_ratio=meta.get("turnover_ratio"),
            reported_as_of=meta.get("turnover_as_of") or meta.get("as_of"))
        turnover_block = block.to_dict()
        wh_series, wh_top = _te.weight_history_series(
            ticker, db=db_path, top_n=int(getattr(config, "weight_history_top_n", 8)))
        turnover_block["weight_history"] = {"series": wh_series, "top": wh_top}
    except Exception:  # noqa: BLE001 — turnover is additive, never breaks the report
        log.debug("turnover block unavailable for %s", ticker, exc_info=True)

    bundle = {
        "fund": ticker,
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "analysis": analysis,
        "turnover": turnover_block,
        "active": active_data,
        "bubble_map": bubble,
        "quality_matrix": matrix,
        "fund_meta": meta,
        "benchmarks": selected,
        "benchmark_resolution": resolution.to_dict(),
        "attribution": attribution_data,
        "history": history,
        "benchmark_meta": benchmark_meta,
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
    html_text = builder.render_html(data)
    return {
        "available": True,
        "html": html_text,
        "data": data,
        "calls": market.call_count,
        "fund": ticker,
    }


def compute_fund_turnover(
    fund: str, *, top_n: int = 10,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Turnover & weight-drift block for one fund (§5). Banks the current run
    (so it becomes the newest snapshot), then decomposes stored history."""
    from . import turnover_engine as _te
    from .providers.marketdata import MarketDataProvider

    config = get_config()
    ticker = normalize_ticker(fund)
    cache = Cache()
    market = MarketDataProvider(cache=cache)
    if progress:
        progress(1, 3, f"Analyzing {ticker}")
    analyze_fund(ticker, top_n=top_n, max_workers=config.max_workers)   # records history
    if progress:
        progress(2, 3, "Reading snapshots & prices")
    meta = market.get_fund_meta(ticker) or {}
    block = _te.compute_turnover_block(
        ticker, db=paths.history_db_path(), market=market, config=config,
        reported_ratio=meta.get("turnover_ratio"),
        reported_as_of=meta.get("turnover_as_of") or meta.get("as_of"))
    if progress:
        progress(3, 3, "Done")
    return {"fund": ticker, "fund_name": meta.get("name"), "turnover": block.to_dict()}


def analyze_holding(
    fund: str,
    symbol: str,
    window: str | None = None,
    *,
    top_n_holdings: int = 25,
    cross_fund: dict[str, Any] | None = None,
    analysis: dict[str, Any] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Compose the single-security detail view for ``symbol`` within ``fund`` (§3).

    Reuses the holdings row (analyst/fundamentals verbatim → consistency), the
    benchmark resolver, and the market provider's history; the composition is
    pure. Pass a prior ``analysis`` dict to skip re-analyzing the fund. Expected
    failures surface as :class:`ValueError`.
    """
    from . import benchmark as bench
    from . import holding_detail as hd
    from .providers.marketdata import MarketDataProvider

    try:
        ticker = normalize_ticker(fund)
        target = normalize_ticker(symbol)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    config = get_config()
    win = str(window or getattr(config, "holding_detail_history_window", "1Y"))
    freq = str(getattr(config, "return_frequency", "weekly"))
    if analysis is None:
        analysis = analyze_fund(ticker, top_n=top_n_holdings, max_workers=config.max_workers,
                                record_history=False)
    row = next((r for r in analysis.get("rows_ext", [])
                if str(r.get("symbol", "")).upper() == target.upper()), None)
    if row is None:
        raise ValueError(f"{target} is not among {ticker}'s analyzed holdings")

    cache = Cache()
    market = MarketDataProvider(cache=cache)

    def _prices(sym):
        if progress:
            progress(1, 3, f"history {sym}")
        return (market.get_price_history(sym) or {}).get("total_return")

    symbol_prices = _prices(target)
    fund_prices = _prices(ticker)
    # Benchmark for the fund. Empirical validation MUST run here too — the
    # detail view's beta is user-facing, and skipping the returns_fetcher left
    # this path on the raw metadata guess while the report auto-switched
    # (audit F-5: report and holding detail could name different benchmarks).
    # Candidate histories go through the shared cache, so the cost is one-time.
    resolver_cfg = bench.ResolverConfig.from_config(config)

    def _bench_returns(sym: str):
        from .analytics import to_returns, window_slice

        series = _prices(sym)
        if series is None or len(series) < 2:
            return None
        return to_returns(window_slice(series, str(getattr(config, "validation_window", "3y"))), "weekly")

    resolution = bench.resolve(ticker, market.get_fund_meta(ticker) or {},
                               holdings=analysis.get("rows_ext"), config=resolver_cfg,
                               returns_fetcher=_bench_returns)
    benchmark_symbol = resolution.primary
    benchmark_prices = _prices(benchmark_symbol) if benchmark_symbol else None

    # fundamentals only if a provider is configured (reuse — never fetch anew here)
    fundamentals = None
    fundamentals_configured = bool(resolve_fmp_key(config))
    if fundamentals_configured:
        try:
            client = build_signals_client(config, cache)
            if client is not None and hasattr(client, "get_fundamentals"):
                fundamentals = client.get_fundamentals(target)
        except Exception:  # noqa: BLE001 — fundamentals are optional
            log.debug("fundamentals fetch failed for %s", target, exc_info=True)

    detail = hd.compose_holding_detail(
        row, fund_symbol=ticker, benchmark_symbol=benchmark_symbol, window=win, frequency=freq,
        symbol_prices=symbol_prices, fund_prices=fund_prices, benchmark_prices=benchmark_prices,
        as_of=(market.get_price_history(target) or {}).get("as_of"),
        fundamentals=fundamentals, fundamentals_configured=fundamentals_configured,
        cross_fund=cross_fund,
    )
    payload = detail.to_dict()

    # Recent headlines (§B6) — the SAME block the stock report renders, built by
    # the same component so the two surfaces cannot drift. The markup is
    # produced here rather than reimplemented in JS for exactly that reason.
    from .providers import news as _news
    from .report.news_block import render_news

    try:
        client = build_signals_client(config, cache) if fundamentals_configured else None
    except Exception:  # noqa: BLE001
        client = None
    news_block = _news.fetch_news(
        target, fmp_client=client, cache=cache,
        enabled=bool(getattr(config, "enable_news", True)),
        count=int(getattr(config, "news_count", 8)),
        window_days=int(getattr(config, "news_window_days", 30)),
        ttl_minutes=int(getattr(config, "news_ttl_minutes", 45)))
    payload["news"] = news_block.to_dict()
    payload["news_html"] = "".join(render_news(payload["news"]))
    return payload


def fund_visual_analytics(
    fund: str,
    *,
    window: str | None = None,
    y_axis: str = "return",
    risk_axis: str | None = None,
    top_n_holdings: int = 30,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Compute the three CIO-class visuals for a fund in one fetch pass (§1/§2/§3):
    the risk/return bubble map, the quality/risk matrix (if the composite is
    available), and the allocation-vs-benchmark panel. Reuses one analysis and
    one set of per-holding histories; the math is pure."""
    from . import benchmark as bench
    from . import visual_analytics as va
    from .providers.marketdata import MarketDataProvider

    try:
        ticker = normalize_ticker(fund)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc
    config = get_config()
    win = str(window or getattr(config, "bubble_window", "") or getattr(config, "attribution_window", "1Y"))
    freq = str(getattr(config, "return_frequency", "weekly"))
    r_axis = str(risk_axis or getattr(config, "matrix_risk_axis", "vol"))

    if progress:
        progress(1, 4, f"Analyzing {ticker}")
    analysis = analyze_fund(ticker, top_n=top_n_holdings, max_workers=config.max_workers, record_history=False)
    rows_ext = list(analysis.get("rows_ext") or [])

    cache = Cache()
    market = MarketDataProvider(cache=cache)
    equities = [r for r in rows_ext if r.get("symbol") and "non-equity" not in (r.get("flags") or [])
                and (r.get("weight") or 0) > 0]
    price_series: dict[str, Any] = {}
    for i, r in enumerate(equities):
        if progress:
            progress(2, 4, f"history {r['symbol']}")
        price_series[r["symbol"]] = (market.get_price_history(r["symbol"]) or {}).get("total_return")
    fund_prices = (market.get_price_history(ticker) or {}).get("total_return")

    # Validation runs here too — the bubble map's benchmark line must be the
    # same empirically-validated primary the report shows (audit F-5).
    def _bench_returns(sym: str):
        from .analytics import to_returns, window_slice

        series = (market.get_price_history(sym) or {}).get("total_return")
        if series is None or len(series) < 2:
            return None
        return to_returns(window_slice(series, str(getattr(config, "validation_window", "3y"))), "weekly")

    resolution = bench.resolve(ticker, market.get_fund_meta(ticker) or {}, holdings=rows_ext,
                               config=bench.ResolverConfig.from_config(config),
                               returns_fetcher=_bench_returns)
    bench_sym = resolution.primary
    bench_prices = (market.get_price_history(bench_sym) or {}).get("total_return") if bench_sym else None

    min_obs = int(getattr(config, "portfolio_min_obs", 52) // 2 or 20)
    bubble = va.compute_bubble_map(
        rows_ext, {s: p for s, p in price_series.items() if p is not None}, fund_prices,
        window=win, frequency=freq, min_obs=min_obs, top_n=int(getattr(config, "bubble_top_n", 30)),
        y_axis=y_axis, benchmark_symbol=bench_sym, benchmark_prices=bench_prices).to_dict()

    composite_by_symbol: dict[str, float] = {}
    if resolve_fmp_key(config):
        if progress:
            progress(3, 4, "Composite (signals)")
        try:
            sig = fetch_signals(analysis, confirm_over_budget=True)
            if sig.get("available"):
                composite_by_symbol = {s: v["percentile"] for s, v in (sig.get("scores") or {}).items()
                                       if v.get("percentile") is not None}
        except Exception:  # noqa: BLE001
            log.debug("signals unavailable for matrix", exc_info=True)
    risk_by_symbol = {p["symbol"]: p.get("volatility") for p in bubble["points"]}
    matrix = va.compute_quality_matrix(rows_ext, composite_by_symbol or None, risk_by_symbol,
                                       risk_axis=r_axis, signals_available=bool(composite_by_symbol)).to_dict()

    if progress:
        progress(4, 4, "Allocation vs benchmark")
    try:
        active = fund_active_weights(ticker, analysis=analysis)
    except Exception:  # noqa: BLE001
        active = None
        log.debug("active weights unavailable", exc_info=True)

    return {"fund": ticker, "window": win, "y_axis": y_axis, "risk_axis": r_axis,
            "bubble_map": bubble, "quality_matrix": matrix, "active": active}


def fund_active_weights(
    fund: str,
    *,
    top_n_holdings: int = 25,
    analysis: dict[str, Any] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Allocation vs benchmark: active weights, active share, fee pairing (§3).

    Fetches the resolved benchmark ETF's holdings through the existing issuer
    provider path (the one new fetch), reuses fund meta for expense ratios, and
    computes everything with the pure :mod:`fund_analyzer.active_weights` math.
    """
    from . import active_weights as aw
    from . import benchmark as bench
    from .core import canonical_symbol
    from .providers.marketdata import MarketDataProvider

    try:
        ticker = normalize_ticker(fund)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    config = get_config()
    if analysis is None:
        if progress:
            progress(1, 4, f"Analyzing {ticker}")
        analysis = analyze_fund(ticker, top_n=top_n_holdings, max_workers=config.max_workers,
                                record_history=False)
    fund_rows = list(analysis.get("rows_ext") or [])

    cache = Cache()
    market = MarketDataProvider(cache=cache)
    provider = YahooProvider(cache=cache)
    chain = build_holdings_chain(provider, cache, config.holdings_providers)

    # Resolve the benchmark. For allocation the STATED/prospectus proxy is the
    # like-for-like target — EXCEPT when the fund is its own index (QQQ→Nasdaq),
    # in which case there is no like-for-like reference and the whole section is
    # suppressed (§1.2/§2.3). The old code silently benchmarked such a fund
    # against ITSELF (bench_rows = fund_rows), producing 0% active share, all
    # +0.00% actives, identical over/under tables and a fund-vs-itself cost row.
    if progress:
        progress(2, 4, "Resolving benchmark")
    resolution = bench.resolve(ticker, market.get_fund_meta(ticker) or {},
                               holdings=fund_rows, config=bench.ResolverConfig.from_config(config))

    fund_meta = market.get_fund_meta(ticker) or {}

    if resolution.degenerate:
        # Fund IS its own benchmark: do NOT fetch or compare — hand the gate a
        # degenerate flag and the disclosure line, and let it suppress.
        label = resolution.self_index or ticker
        degenerate_line = (
            f"{ticker} tracks the {resolution.self_index_name or label}, which is its own "
            "benchmark; relative-allocation and relative-cost analysis are not applicable.")
        result = aw.compute_active_analysis(
            ticker, label, fund_rows, [],
            benchmark_name=resolution.self_index_name,
            fund_as_of=analysis.get("holdings_as_of"),
            fund_expense=fund_meta.get("expense_ratio"),
            fund_sector_weights=fund_meta.get("sector_weights"),
            unanalyzed_tail=analysis.get("unanalyzed_tail"),
            min_coverage=float(getattr(config, "active_share_min_coverage", 0.9)),
            canonicalize=canonical_symbol,
            degenerate=True, degenerate_line=degenerate_line,
        )
        return result.to_dict()

    benchmark_symbol = resolution.stated or resolution.primary
    if not benchmark_symbol:
        raise ValueError(f"could not resolve a benchmark for {ticker}")

    if progress:
        progress(3, 4, f"Fetching {benchmark_symbol} holdings")
    # A non-degenerate fund whose stated benchmark still resolves to the fund's
    # own ticker (should not happen after the degenerate branch, but guard) is
    # treated as missing rather than self-compared.
    if canonical_symbol(benchmark_symbol) == canonical_symbol(ticker):
        bench_rows, bench_full, bench_as_of = [], True, None
    else:
        bench_result = resolve_holdings(benchmark_symbol, provider, chain, [])
        bench_rows = [{"symbol": h.symbol, "weight": h.weight, "name": h.name,
                       "sector": getattr(h, "sector", None)} for h in bench_result.holdings]
        bench_full, bench_as_of = bench_result.full, bench_result.as_of

    bench_meta = market.get_fund_meta(benchmark_symbol) or {}

    result = aw.compute_active_analysis(
        ticker, benchmark_symbol, fund_rows, bench_rows,
        benchmark_name=bench_meta.get("name"), benchmark_full=bench_full,
        fund_as_of=analysis.get("holdings_as_of"), benchmark_as_of=bench_as_of,
        fund_expense=fund_meta.get("expense_ratio"), benchmark_expense=bench_meta.get("expense_ratio"),
        fund_sector_weights=fund_meta.get("sector_weights"),
        benchmark_sector_weights=bench_meta.get("sector_weights"),
        unanalyzed_tail=analysis.get("unanalyzed_tail"),
        min_coverage=float(getattr(config, "active_share_min_coverage", 0.9)),
        fee_years=int(getattr(config, "fee_drag_years", 10)),
        fee_principal=float(getattr(config, "fee_drag_principal", 10_000.0)),
        canonicalize=canonical_symbol,
    )
    return result.to_dict()


def fund_attribution(
    fund: str,
    window: str | None = None,
    top_n: int = 5,
    *,
    top_n_holdings: int = 10,
    depth: dict[str, Any] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Return-attribution for a fund over a window (§2). Reuses analyze_fund's
    analyzed rows + the market provider's price history; the math is pure."""
    from . import attribution as attrib
    from .analytics import period_return
    from .providers.marketdata import MarketDataProvider

    try:
        ticker = normalize_ticker(fund)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    config = get_config()
    win = str(window or getattr(config, "attribution_window", "1Y"))
    analysis = analyze_fund(ticker, top_n=top_n_holdings, depth=depth,
                            max_workers=config.max_workers, record_history=False)
    rows = [r for r in analysis.get("rows_ext", []) if r.get("symbol")]

    cache = Cache()
    market = MarketDataProvider(cache=cache)
    returns_by_symbol: dict[str, float | None] = {}
    equities = [r for r in rows if "non-equity" not in (r.get("flags") or []) and (r.get("weight") or 0) > 0]
    for i, r in enumerate(equities):
        sym = r["symbol"]
        if progress:
            progress(i + 1, len(equities), f"history {sym}")
        hist = market.get_price_history(sym)
        series = (hist or {}).get("total_return")
        returns_by_symbol[sym] = period_return(series, win) if series is not None else None
    fund_hist = market.get_price_history(ticker)
    fund_ret = period_return((fund_hist or {}).get("total_return"), win) if fund_hist else None

    att = attrib.compute_attribution(rows, returns_by_symbol, window=win, fund_window_return=fund_ret)
    return {
        "fund": ticker, "fund_name": analysis.get("fund"),
        "as_of": (fund_hist or {}).get("as_of"),
        "analyzed_coverage": analysis.get("top_n_weight"),
        **att.to_dict(n=top_n),
    }


def analyze_portfolio_csv(
    csv_text: str,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    as_of: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Full portfolio (Markowitz/CAPM) analysis from a user CSV (v6, §10).

    Wires the real providers — total-return price history and fund holdings —
    into the pure orchestration in :mod:`fund_analyzer.portfolio_engine`. All
    network lives here; the analysis itself is deterministic and offline.
    ``overrides`` (freq/window/allow_shorts/max_weight/rf_annual/proxy/…) beat
    config. Returns the serializable result dict.
    """
    import datetime as _dt

    from . import portfolio_engine as pe
    from .providers.marketdata import MarketDataProvider

    config = get_config()
    cache = Cache()
    market = MarketDataProvider(cache=cache)
    provider = YahooProvider(cache=cache)
    chain = build_holdings_chain(provider, cache, config.holdings_providers)

    _price_cache: dict[str, Any] = {}

    def price_history(symbol: str):
        if symbol not in _price_cache:
            hist = market.get_price_history(symbol)
            _price_cache[symbol] = (hist or {}).get("total_return")
        return _price_cache[symbol]

    _holdings_cache: dict[str, Any] = {}

    def holdings_lookup(symbol: str):
        if symbol in _holdings_cache:
            return _holdings_cache[symbol]
        result = None
        try:
            meta = market.get_fund_meta(symbol) or {}
            qt = str(meta.get("quote_type") or "").upper()
            if qt in ("ETF", "MUTUALFUND", "FUND", ""):     # try funds (and unknowns)
                res = resolve_holdings(normalize_ticker(symbol), provider, chain, [])
                holdings = [
                    {"symbol": h.symbol, "weight": h.weight, "sector": getattr(h, "sector", None)}
                    for h in res.holdings if h.weight and h.weight > 0
                ]
                if len(holdings) >= 2:                       # a real fund decomposition
                    result = (holdings, bool(res.full))
        except Exception:  # noqa: BLE001 — a non-fund / failed lookup is just "direct"
            log.debug("holdings lookup failed for %s (treated as direct)", symbol, exc_info=True)
        _holdings_cache[symbol] = result
        return result

    settings = pe.PortfolioSettings.from_config(config, **overrides)
    as_of = as_of or _dt.date.today().isoformat()
    return pe.run_portfolio_analysis(
        csv_text, settings, price_history,
        holdings_lookup=holdings_lookup, as_of=as_of, progress=progress,
    )


def benchmark_debug(
    fund: str,
    top_n: int = 10,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Full benchmark-resolution trace for a fund (the ``benchmark-debug`` tool).

    Runs the identical resolver the report uses — registry → category →
    holdings → empirical validation — with a real return-history fetcher, and
    returns the resolution dict plus the raw category. This is the user's
    one-command double-check that a benchmark is right (§5). Expected failures
    surface as :class:`ValueError`.
    """
    from . import benchmark as bench
    from .analytics import to_returns, window_slice
    from .providers.marketdata import MarketDataProvider

    try:
        ticker = normalize_ticker(fund)
    except FundAnalyzerError as exc:
        raise ValueError(str(exc)) from exc

    config = get_config()
    # Missing holdings must NOT abort resolution: the registry (Layer 0) and
    # category (Layer 1) need no holdings at all, and the registry exists
    # precisely for funds Yahoo can't serve holdings for (audit F-1). Degrade
    # to holdings=[] and let the resolver disclose what it had to work with.
    holdings_note: str | None = None
    try:
        analysis = analyze_fund(ticker, top_n=top_n, record_history=False,
                                max_workers=config.max_workers)
        rows_ext = [
            r for r in analysis.get("rows_ext", [])
            if r.get("symbol") and "non-equity" not in (r.get("flags") or [])
        ]
    except HoldingsUnavailableError as exc:
        rows_ext = []
        holdings_note = (f"Holdings unavailable for {ticker} ({exc}); resolved from "
                         "registry/category metadata and return history only.")
    cache = Cache()
    market = MarketDataProvider(cache=cache)
    meta = market.get_fund_meta(ticker) or {}
    override = _configured_benchmarks(config, ticker)
    resolver_cfg = bench.ResolverConfig.from_config(config)
    val_window = str(getattr(config, "validation_window", "3y"))

    price_cache: dict[str, Any] = {}

    def _prices(symbol: str) -> dict[str, Any]:
        if symbol not in price_cache:
            if progress is not None:
                progress(len(price_cache) + 1, len(price_cache) + 1, f"history {symbol}")
            price_cache[symbol] = market.get_price_history(symbol) or {}
        return price_cache[symbol]

    def _returns(symbol: str):
        series = (_prices(symbol) or {}).get("total_return")
        if series is None or len(series) < 2:
            return None
        return to_returns(window_slice(series, val_window), "weekly")

    resolution = bench.resolve(ticker, meta, holdings=rows_ext, override=override,
                               config=resolver_cfg, returns_fetcher=_returns)
    return {
        "fund": ticker,
        "fund_name": meta.get("name"),
        "category": meta.get("category"),
        "family": resolver_cfg.family,
        "validation_margin": resolver_cfg.validation_margin,
        "validation_min_obs": resolver_cfg.validation_min_obs,
        "holdings_note": holdings_note,
        "resolution": resolution.to_dict(),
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


def default_report_filename(fund: str, extension: str = "html") -> str:
    """``{FUND}_{YYYY-MM-DD}_report.{ext}`` (§14.1 / PDF §2)."""
    import datetime as _dt

    from .security import safe_filename

    return f"{safe_filename(fund, default='FUND')}_{_dt.date.today().isoformat()}_report.{extension}"


def write_report_pdf(html: str, pdf_path: str, engine: str | None = None):
    """Render report HTML to a PDF, degrading to browser print on failure.

    Thin engine-layer wrapper so the GUI (which imports the engine only) and
    the CLI share one path. ``engine`` defaults to config ``pdf_engine``.
    Returns a :class:`fund_analyzer.report.pdf.PdfResult`.
    """
    from .report.pdf import DEFAULT_ENGINE, PDF_ENGINES, render_pdf_with_fallback

    if engine is None:
        engine = str(getattr(get_config(), "pdf_engine", DEFAULT_ENGINE) or DEFAULT_ENGINE)
    if engine not in PDF_ENGINES:  # malformed config → documented default
        log.warning("unknown pdf_engine %r — using %s", engine, DEFAULT_ENGINE)
        engine = DEFAULT_ENGINE
    return render_pdf_with_fallback(html, pdf_path, engine)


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


def _source_from_depth(depth_desc: str | None) -> str:
    """Extract the holdings source from a depth_desc like
    'top 10 (as reported by Yahoo top-10)' → 'Yahoo top-10'."""
    if not depth_desc:
        return "unknown source"
    marker = "as reported by "
    if marker in depth_desc:
        tail = depth_desc.split(marker, 1)[1]
        return tail.rstrip(") ").strip() or "unknown source"
    return str(depth_desc)


def _analyzed_count_from_depth(depth_desc: str | None) -> int | None:
    """'top 10 (…)' → 10; None when not parseable."""
    if not depth_desc:
        return None
    import re
    m = re.search(r"top\s+(\d+)", str(depth_desc), re.IGNORECASE)
    return int(m.group(1)) if m else None


def history_segments(fund: str, db: str | Path | None = None,
                     min_points: int | None = None) -> dict[str, Any]:
    """Comparability-segmented history for the chart (§A3/A4). Never raises."""
    from . import history_view as hv

    try:
        cfg_min = int(getattr(get_config(), "history_min_points", 3))
    except Exception:  # noqa: BLE001
        cfg_min = 3
    runs = history_runs(fund, db)
    return hv.segment_history(runs, min_points=min_points if min_points is not None else cfg_min)


def history_runs(fund: str, db: str | Path | None = None) -> list[dict[str, Any]]:
    """All snapshots for one fund as plain dicts, oldest first.

    Each row gains its full, untruncated basis label and coverage band (§A5);
    the caller (or :func:`history_segments`) uses the basis to segment the chart
    so only same-basis runs connect (§A3)."""
    from . import history_view as hv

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
            "holdings_full": r.holdings_full,
            "total_holdings_count": r.total_holdings_count,
            "holdings_source": _source_from_depth(r.depth_desc),
            "basis_label": hv.basis_label({
                "holdings_source": _source_from_depth(r.depth_desc),
                "holdings_full": r.holdings_full, "top_n_weight": r.top_n_weight,
                "coverage": r.coverage,
                "analyzed_count": _analyzed_count_from_depth(r.depth_desc),
                "total_holdings_count": r.total_holdings_count}),
            "coverage_band": hv.coverage_band({"top_n_weight": r.top_n_weight,
                                               "coverage": r.coverage}),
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
    # Snapshot hygiene (§A2): coalesce re-analyses within the configured window.
    try:
        min_interval = float(getattr(get_config(), "snapshot_min_interval_hours", 6.0))
    except Exception:  # noqa: BLE001
        min_interval = 6.0
    result["run_id"] = history.record_run(db, result, min_interval_hours=min_interval)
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
            "target_stat": r.quote.target_stat,  # "median" | "mean" (report target-source column)
            "upside": r.quote.upside,
            "n_analysts": r.quote.n_analysts,
            "flags": list(r.quote.flags),
            "quote_type": r.quote.quote_type,
            "in_blend": r.in_blend,
            "trailing_pe": r.quote.trailing_pe,
            "forward_pe": r.quote.forward_pe,
            "market_cap": r.quote.market_cap,  # holdings-weighted cap-tier detection
            "dispersion": r.quote.dispersion,
            "error": r.quote.error,
        }
        for r in report.rows
    ]
    result: dict[str, Any] = {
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
    # Data-quality confidence line (basis + freshness; the report path adds the
    # category + benchmark-validation facts once those are resolved).
    from . import data_quality as _dq

    result["data_quality"] = _dq.assess(result).to_dict()
    return result
