"""Orchestration for the per-stock report (§11 entry point).

Fetches everything through injected providers (so it is fully fake-able in
tests), composes the pure blocks, renders charts, tracks changes against the
last SQLite snapshot, and returns one serializable report dict for the renderer.

Design contracts:
* The quote and its upside come from the SAME provider + model the fund table
  uses, and the composite from the SAME signal bundles + score_holdings — so the
  numbers equal the fund/holding-detail views (§13.1).
* No FMP key → a reduced report (Yahoo price + analyst targets intact), never
  fabricated data (§13.9).
* A fund/ETF ticker returns a redirect marker instead of a stock report.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from . import analytics as an
from . import benchmark as bench
from . import glossary as gl
from . import history
from . import stock_checklist as sc
from . import stock_eval as se
from . import stock_report as srp
from . import stock_sections as ss
from .config import Config
from .core import Holding, evaluate_quote, fetch_quotes

log = logging.getLogger(__name__)

WINDOW_DEFAULT = "1Y"
FIVE_YEAR = "5Y"


def _price(market: Any, symbol: str | None):
    if not symbol or market is None:
        return None
    try:
        hist = market.get_price_history(symbol) or {}
        return hist.get("total_return")
    except Exception:
        log.debug("price history failed for %s", symbol, exc_info=True)
        return None


def _as_of(market: Any, symbol: str) -> str | None:
    try:
        return (market.get_price_history(symbol) or {}).get("as_of")
    except Exception:
        return None


def _is_fund_type(quote_type: str | None, profile: dict | None) -> bool:
    if profile and (profile.get("is_etf") or profile.get("is_fund")):
        return True
    return str(quote_type or "").upper() in ("ETF", "MUTUALFUND", "FUND")


def build_stock_report(
    ticker: str,
    *,
    config: Config | None = None,
    market: Any = None,
    quote_provider: Any = None,
    fmp_client: Any = None,
    history_db: str | None = None,
    window: str = WINDOW_DEFAULT,
    progress: Callable[[int, int, str], None] | None = None,
    save_snapshot: bool = True,
    now: str | None = None,
) -> dict[str, Any]:
    """Fetch, compose, and assemble the per-stock report dict (§11).

    Returns ``{"kind": "redirect", "to": "fund", "ticker": ...}`` when the
    ticker is a fund/ETF, else ``{"kind": "stock", ...}``.
    """
    from .core import normalize_ticker
    from .engine import get_config

    config = config or get_config()
    symbol = normalize_ticker(ticker)
    frequency = "weekly"

    def step(i: int, n: int, label: str) -> None:
        if progress is not None:
            try:
                progress(i, n, label)
            except Exception:
                log.debug("progress raised", exc_info=True)

    # -- providers (built lazily so tests can inject fakes) -------------------
    if market is None:
        from .cache import Cache
        from .providers.marketdata import MarketDataProvider
        market = MarketDataProvider(cache=Cache())
    if quote_provider is None:
        from .engine import build_quote_provider
        quote_provider = build_quote_provider(config)
    if fmp_client is None:
        from .engine import build_signals_client
        fmp_client = build_signals_client(config)
    has_fmp = bool(fmp_client and getattr(fmp_client, "available", lambda: False)())

    step(1, 8, f"Fetching quote for {symbol}")
    quotes = fetch_quotes([Holding(symbol, 1.0)], quote_provider)
    if quotes:
        quote = evaluate_quote(quotes[0])
    else:  # pragma: no cover - defensive; fetch_quotes returns one per holding
        from .core import UpsideQuote

        quote = evaluate_quote(UpsideQuote(symbol=symbol))

    # -- profile (identity) + fund/ETF redirect ------------------------------
    profile = _safe(fmp_client, "get_profile", symbol) if has_fmp else None
    if _is_fund_type(quote.quote_type, profile):
        return {"kind": "redirect", "to": "fund", "ticker": symbol,
                "reason": f"{symbol} is a fund/ETF; showing the fund report instead."}

    step(2, 8, "Fetching price history")
    symbol_prices = _price(market, symbol)
    as_of = _as_of(market, symbol) or (profile or {}).get("as_of")

    # -- benchmark + sector ETF ----------------------------------------------
    step(3, 8, "Resolving benchmark & sector")
    meta = _safe(market, "get_fund_meta", symbol) or {}
    if profile and profile.get("sector"):
        meta.setdefault("category", profile.get("sector"))
    resolution = _resolve_benchmark(symbol, meta, market, config)
    benchmark_symbol = resolution.primary if resolution else None
    benchmark_prices = _price(market, benchmark_symbol)
    sector_info = srp_resolve_sector(profile, config)
    sector_symbol = sector_info["proxy"] if sector_info else None
    sector_prices = _price(market, sector_symbol)

    # -- peers + signal bundles (stock + peers scored together) --------------
    step(4, 8, "Fetching peers & signals")
    peers = (_safe(fmp_client, "get_peers", symbol) or []) if has_fmp else []
    peers = [p for p in peers if p and p != symbol][:6]
    self_bundle, peer_bundles = _signal_bundles(symbol, quote, peers, fmp_client, config, has_fmp)

    # -- extended fundamentals / key metrics / earnings / dividends ----------
    step(5, 8, "Fetching fundamentals & earnings")
    fundamentals = _safe(fmp_client, "get_fundamentals", symbol) if has_fmp else None
    key_metrics = _safe(fmp_client, "get_key_metrics", symbol) if has_fmp else None
    earnings = _safe(fmp_client, "get_earnings", symbol) if has_fmp else None
    dividends_raw = _safe(fmp_client, "get_dividends", symbol) if has_fmp else None
    logo_bytes = _safe(fmp_client, "get_logo_bytes", symbol, (profile or {}).get("logo_url")) if (has_fmp and profile) else None

    # -- compose the core model ----------------------------------------------
    step(6, 8, "Composing report")
    data = srp.compose_stock_report(
        symbol=symbol, quote=quote, weights=config.signal_weights,
        self_bundle=self_bundle, peer_bundles=peer_bundles, enable_momentum=config.enable_momentum,
        profile=profile, logo_bytes=logo_bytes, peer_symbols=peers, earnings=earnings,
        fundamentals=fundamentals, symbol_prices=symbol_prices, benchmark_prices=benchmark_prices,
        benchmark_symbol=benchmark_symbol, window=window, frequency=frequency, as_of=as_of,
        has_fmp=has_fmp)

    # -- evaluation + key points + checklist ---------------------------------
    evaluation = se.build_global_evaluation(data)
    key_points = se.build_key_points(data)
    checklist = sc.evaluate_checklist(data, config.stock_checklist)

    # -- analytical sections --------------------------------------------------
    step(7, 8, "Building sections & charts")
    comparison = ss.build_comparison(
        symbol=symbol, symbol_prices=symbol_prices, benchmark_prices=benchmark_prices,
        sector_prices=sector_prices, benchmark_symbol=benchmark_symbol,
        sector_symbol=sector_symbol, window=window, frequency=frequency)
    five_year = ss.build_five_year(
        symbol=symbol, symbol_prices=symbol_prices, benchmark_prices=benchmark_prices,
        sector_prices=sector_prices, benchmark_symbol=benchmark_symbol,
        sector_symbol=sector_symbol, window=FIVE_YEAR)
    technicals = ss.build_technicals(symbol_prices)
    earnings_block = ss.build_earnings_block(earnings)
    eps_ttm = _latest_eps(earnings)
    week52 = technicals.get("week52")
    merged_metrics = _merged_metrics(key_metrics, quote, profile, data)
    key_figures = ss.build_key_figures(
        metrics=merged_metrics, week52=week52,
        next_earnings_date=(earnings or {}).get("next_date"), eps_ttm=eps_ttm,
        as_of=(key_metrics or {}).get("as_of") or as_of)
    valuation_history = ss.build_valuation_history(
        current=merged_metrics.get("pe"), history=_pe_history(earnings, merged_metrics))
    dividends = ss.build_dividends(dividends_raw, dividend_yield=merged_metrics.get("dividend_yield"),
                                   payout_ratio=merged_metrics.get("payout_ratio"))
    ownership = ss.build_ownership(insider=self_bundle.get("insider"),
                                   institutional=self_bundle.get("institutional"))

    peer_table = _peer_table(symbol, data, peer_bundles, peers, has_fmp)

    # -- change tracking (prior snapshot) ------------------------------------
    snapshot = sc.snapshot_from_data(data, checklist)
    prior = history.latest_stock_snapshot(history_db, symbol) if history_db else None
    changes = sc.build_change_report(snapshot, prior, labels=checklist.label_map())
    if save_snapshot and history_db:
        history.record_stock_snapshot(history_db, snapshot)

    # -- charts (rendered here; base64 → serializable) -----------------------
    charts = _render_charts(symbol, symbol_prices, benchmark_prices, sector_prices,
                            benchmark_symbol, sector_symbol, window, earnings_block, config)

    # -- glossary (auto-collected) -------------------------------------------
    collector = gl.TermCollector()
    gl.register_report_terms(collector, data=data, key_figures=key_figures, comparison=comparison,
                             technicals=technicals, five_year=five_year, dividends=dividends,
                             ownership=ownership, earnings=earnings_block,
                             valuation_history=valuation_history, checklist=checklist)
    glossary_entries, glossary_missing = gl.build_glossary(collector.terms)
    if glossary_missing:  # pragma: no cover - would be a drift bug
        log.warning("glossary drift: marked terms without definitions: %s", glossary_missing)

    step(8, 8, "Finalizing")
    report = {
        "kind": "stock", "symbol": symbol, "window": window, "as_of": as_of,
        "generated_at": now or history.utc_now_iso(),
        "degraded": data.degraded, "degraded_reasons": list(data.degraded_reasons),
        "data": data.to_dict(),
        "evaluation": _eval_to_dict(evaluation),
        "key_points": [{"key": p.key, "text": p.text, "materiality": p.materiality} for p in key_points],
        "checklist": _checklist_to_dict(checklist),
        "changes": _changes_to_dict(changes),
        "comparison": comparison, "peer_table": peer_table, "five_year": five_year,
        "key_figures": key_figures, "earnings": earnings_block, "technicals": technicals,
        "valuation_history": valuation_history, "dividends": dividends, "ownership": ownership,
        "glossary": [{"key": e.key, "term": e.term, "definition": e.definition} for e in glossary_entries],
        "benchmark": {"symbol": benchmark_symbol,
                      "name": getattr(resolution, "primary_name", None) if resolution else None},
        "sector": sector_info,
        "provenance": _provenance(data, has_fmp, resolution, sector_info, window),
        "charts": charts,
        "caveats": list(data.caveats),
    }
    return report


def generate_stock_report(ticker: str, **kw: Any) -> dict[str, Any]:
    """Build + render one stock report; returns html, the report dict, and the
    canonical filenames. Passes a redirect marker straight through (§11)."""
    rep = build_stock_report(ticker, **kw)
    if rep.get("kind") == "redirect":
        return rep
    from .report.stock_builder import render_stock_html, stock_report_filename
    html = render_stock_html(rep)
    date_str = (rep.get("generated_at") or "")[:10] or "report"
    return {"kind": "stock", "report": rep, "html": html, "symbol": rep["symbol"],
            "degraded": rep.get("degraded", False),
            "filename_html": stock_report_filename(rep["symbol"], date_str, "html"),
            "filename_pdf": stock_report_filename(rep["symbol"], date_str, "pdf")}


# --- helpers ------------------------------------------------------------------


def _safe(client: Any, method: str, *args) -> Any:
    if client is None:
        return None
    try:
        return getattr(client, method)(*args)
    except Exception:
        log.debug("%s failed", method, exc_info=True)
        return None


def _resolve_benchmark(symbol, meta, market, config):
    try:
        def returns_fetcher(sym: str):
            ser = _price(market, sym)
            return an.to_returns(ser, "weekly") if ser is not None else None
        # config= must be passed: without it the resolver silently ignores the
        # user's benchmark_matrix/family/margin settings (audit F-8).
        return bench.resolve(symbol, meta, returns_fetcher=returns_fetcher,
                             config=bench.ResolverConfig.from_config(config))
    except Exception:
        log.debug("benchmark resolution failed for %s", symbol, exc_info=True)
        return None


def srp_resolve_sector(profile, config):
    try:
        matrix = bench.load_matrix(override=getattr(config, "benchmark_matrix", None))
        return ss.resolve_sector_etf((profile or {}).get("sector"), matrix.get("sector", {}))
    except Exception:
        log.debug("sector ETF resolution failed", exc_info=True)
        return None


def _signal_bundles(symbol, quote, peers, fmp_client, config, has_fmp):
    """Stock + peer bundles via the shared signal fetch (same as the fund path)."""
    if not has_fmp:
        self_bundle = {"symbol": symbol, "weight": None, "upside": quote.upside,
                       "price": quote.price, "price_avg_200": None, "grades": None,
                       "insider": None, "institutional": None, "fundamentals": None}
        return self_bundle, []
    from .engine import _fetch_signal_bundles
    rows = [{"symbol": symbol, "weight": None, "upside": quote.upside, "price": quote.price}]
    rows += [{"symbol": p, "weight": None, "upside": None, "price": None} for p in peers]
    bundles, _fatal = _fetch_signal_bundles(rows, fmp_client, config, None, include_quote=True)
    by = {b["symbol"]: b for b in bundles}
    self_bundle = by.get(symbol) or {"symbol": symbol, "upside": quote.upside, "price": quote.price}
    peer_bundles = [by[p] for p in peers if p in by]
    return self_bundle, peer_bundles


def _merged_metrics(key_metrics, quote, profile, data):
    """One flat metrics dict for the key-figures table (§6.1)."""
    m: dict[str, Any] = dict(key_metrics or {})
    m.setdefault("market_cap", data.market_cap)
    if quote.forward_pe is not None:
        m.setdefault("forward_pe", quote.forward_pe)
    if quote.trailing_pe is not None:
        m.setdefault("pe", quote.trailing_pe)
    if profile:
        if profile.get("beta") is not None:
            m.setdefault("beta", profile.get("beta"))
        m.setdefault("avg_volume", profile.get("avg_volume"))
        m.setdefault("shares_outstanding", profile.get("shares_outstanding"))
    for k, v in (data.own_metrics or {}).items():
        m.setdefault(k, v)
    return {k: v for k, v in m.items() if v is not None}


def _latest_eps(earnings):
    for row in reversed((earnings or {}).get("history") or []):
        if isinstance(row, dict) and row.get("eps") is not None:
            return float(row["eps"])
    return None


def _pe_history(earnings, metrics):
    """No own P/E time-series available offline → let valuation-history degrade."""
    return None


def _peer_table(symbol, data, peer_bundles, peers, has_fmp):
    own = {"symbol": symbol, "forward_pe": data.own_metrics.get("forward_pe"),
           "pb": data.own_metrics.get("pb"), "ev_ebitda": data.own_metrics.get("ev_ebitda"),
           "roe": data.own_metrics.get("roe"), "net_margin": data.own_metrics.get("net_margin"),
           "revenue_growth": data.own_metrics.get("revenue_growth"),
           "dividend_yield": data.own_metrics.get("dividend_yield")}
    rows = []
    for b in peer_bundles:
        f = b.get("fundamentals") or {}
        rows.append({"symbol": b.get("symbol"), "forward_pe": f.get("forward_pe") or f.get("pe"),
                     "pb": f.get("pb"), "ev_ebitda": f.get("ev_ebitda"), "roe": f.get("roe"),
                     "net_margin": f.get("net_margin"), "revenue_growth": f.get("revenue_growth"),
                     "dividend_yield": f.get("dividend_yield")})
    method = ("Provider peers endpoint (FMP)." if (has_fmp and peers)
              else "No peer set available without a data provider.")
    return ss.build_peer_table(own=own, peers=rows, selection_method=method)


def _render_charts(symbol, sp, bp, xp, bench_sym, sector_sym, window, earnings_block, config):
    charts: dict[str, str] = {}
    if sp is None:
        return charts
    try:
        from .report import charts as ch
        dpi = getattr(config, "chart_dpi", 110)
        refs = {}
        if bench_sym and bp is not None:
            refs[bench_sym] = bp
        if sector_sym and xp is not None:
            refs[sector_sym] = xp
        charts["comparison"] = ch.chart_rebased_performance(symbol, sp, refs, window=window, dpi=dpi)
        charts["five_year"] = ch.chart_rebased_performance(symbol, sp, refs, window=FIVE_YEAR, dpi=dpi)
        charts["drawdown"] = ch.chart_drawdown(symbol, sp, window=FIVE_YEAR, dpi=dpi)
    except Exception:
        log.debug("chart rendering failed", exc_info=True)
    return charts


def _provenance(data, has_fmp, resolution, sector_info, window):
    src_fmp = "FMP" if has_fmp else "unavailable (no key)"
    return [
        {"block": "Identity & profile", "source": src_fmp, "as_of": data.as_of,
         "formula": "Company profile endpoint; logo base64-embedded."},
        {"block": "Analyst view", "source": "Yahoo / FMP consensus", "as_of": data.as_of,
         "formula": "upside = target / price − 1 (third-party consensus)."},
        {"block": "Global Evaluation", "source": "v3 signal engine", "as_of": data.as_of,
         "formula": "Weighted mean of available sub-scores; percentile among peers."},
        {"block": "Risk", "source": "Price history", "as_of": data.as_of,
         "formula": f"OLS beta/R² vs {getattr(resolution,'primary',None)} over {window}; annualized σ."},
        {"block": "Fundamentals & key figures", "source": src_fmp, "as_of": data.as_of,
         "formula": "key-metrics + ratios endpoints; negative-earnings multiples → n/a."},
        {"block": "Technicals", "source": "Price history", "as_of": data.as_of,
         "formula": "SMA/RSI(14)/MACD/12-1 momentum; descriptive only."},
        {"block": "Ownership", "source": src_fmp, "as_of": data.as_of,
         "formula": "Insider net + 13F QoQ (reported with a lag)."},
    ]


def _eval_to_dict(ev):
    return {"headline": ev.headline, "composite": ev.composite, "percentile": ev.percentile,
            "percentile_label": ev.percentile_label, "peer_set_size": ev.peer_set_size,
            "note": ev.note, "weights_used": ev.weights_used, "weights_configured": ev.weights_configured,
            "dimensions": [{"key": d.key, "label": d.label, "score": d.score,
                            "available": d.available, "inputs": d.inputs, "note": d.note}
                           for d in ev.dimensions]}


def _checklist_to_dict(ch):
    return {"header": ch.header, "thresholds": ch.thresholds,
            "criteria": [{"key": c.key, "label": c.label, "value_str": c.value_str,
                          "comparator": c.comparator, "threshold_str": c.threshold_str,
                          "status": c.status, "source": c.source} for c in ch.criteria]}


def _changes_to_dict(cr):
    return {"has_prior": cr.has_prior, "current_as_of": cr.current_as_of,
            "prior_as_of": cr.prior_as_of, "note": cr.note,
            "changes": [{"key": c.key, "label": c.label, "text": c.text} for c in cr.changes]}
