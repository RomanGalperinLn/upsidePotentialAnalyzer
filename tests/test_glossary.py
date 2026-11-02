"""Phase 5 tests (§13.8) — glossary auto-sync (both directions) + clean prose.

* Every marked term has a definition (no drift): build_glossary reports none missing.
* No orphan entries: the glossary page holds exactly the terms the report marks —
  a metric that is absent is never defined, one that is present always is.
* Every definition is plain-language and banned-phrase clean.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fund_analyzer import glossary as gl
from fund_analyzer import stock_checklist as sc
from fund_analyzer import stock_report as sr
from fund_analyzer import stock_sections as ss
from fund_analyzer.core import UpsideQuote
from fund_analyzer.report.narrative import check_compliance

WEIGHTS = {"analyst": 0.4, "insider": 0.15, "institutional": 0.15,
           "fundamentals": 0.2, "momentum": 0.1}
QUOTE = UpsideQuote(symbol="NVDA", price=200.0, target=290.0, upside=0.45, n_analysts=42,
                    target_stat="median", target_low=240.0, target_high=340.0,
                    quote_type="EQUITY", sector="Technology", trailing_pe=55.0,
                    forward_pe=32.5, market_cap=3.2e12, dispersion=0.34)
FUND = {"pe": 55.0, "peg": 1.8, "roe": 0.9, "gross_margin": 0.72, "net_margin": 0.45,
        "debt_equity": 0.2, "revenue_growth": 0.6}
SELF = {"symbol": "NVDA", "weight": 0.076, "upside": 0.45, "price": 200.0, "price_avg_200": 170.0,
        "grades": {"strong_buy": 20, "buy": 15, "hold": 5, "sell": 1, "strong_sell": 0},
        "insider": {"buy_volume": 1000.0, "sell_volume": 400.0, "buy_count": 8, "sell_count": 3},
        "institutional": {"investors": 2200, "investors_prev": 2000}, "fundamentals": FUND}
PEERS = [{"symbol": s, "weight": 0.0, "upside": 0.1, "price": 100.0, "price_avg_200": 100.0,
          "grades": {"strong_buy": 3, "buy": 6, "hold": 8, "sell": 3, "strong_sell": 1},
          "insider": {"buy_volume": 100.0, "sell_volume": 100.0},
          "institutional": {"investors": 1000, "investors_prev": 1000},
          "fundamentals": {"pe": p, "roe": 0.2, "net_margin": 0.15, "gross_margin": 0.5,
                           "debt_equity": 0.4, "revenue_growth": 0.08}}
         for s, p in [("AMD", 40.0), ("INTC", 90.0), ("AVGO", 35.0), ("QCOM", 22.0)]]

IDX = pd.bdate_range("2019-01-01", periods=1500)


def _series(seed):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.02, len(IDX))), index=IDX)


def _full_report_terms(*, with_dividend=True, with_ownership=True):
    prices = _series(1)
    data = sr.compose_stock_report(
        symbol="NVDA", quote=QUOTE, weights=WEIGHTS, self_bundle=SELF, peer_bundles=PEERS,
        peer_symbols=["AMD", "INTC", "AVGO", "QCOM"], fundamentals=FUND, symbol_prices=prices,
        benchmark_prices=_series(2), benchmark_symbol="SPY", as_of="2024-06-30")
    metrics = {"market_cap": 3.2e12, "enterprise_value": 3.3e12, "pe": 55.0, "forward_pe": 32.5,
               "peg": 1.8, "pb": 45.0, "ps": 30.0, "ev_ebitda": 40.0, "gross_margin": 0.72,
               "operating_margin": 0.55, "net_margin": 0.45, "roe": 0.9, "roa": 0.4,
               "debt_equity": 0.2, "current_ratio": 3.5, "fcf_yield": 0.02, "revenue_growth": 0.6,
               "eps_growth": 0.7, "beta": 1.7, "avg_volume": 4.5e8, "shares_outstanding": 2.5e10}
    if with_dividend:  # a genuine non-payer shows no dividend figures at all
        metrics["dividend_yield"] = 0.0004
        metrics["payout_ratio"] = 0.02
    key_figures = ss.build_key_figures(metrics=metrics, eps_ttm=5.0,
                                       week52={"high": 340.0, "low": 200.0, "current": 290.0})
    comparison = ss.build_comparison(symbol="NVDA", symbol_prices=prices, benchmark_prices=_series(2),
                                     sector_prices=_series(3), benchmark_symbol="SPY",
                                     sector_symbol="XLK", window="1Y")
    technicals = ss.build_technicals(prices)
    five_year = ss.build_five_year(symbol="NVDA", symbol_prices=prices, benchmark_prices=_series(2),
                                   sector_prices=_series(3), benchmark_symbol="SPY", sector_symbol="XLK")
    earnings = ss.build_earnings_block({"history": [{"date": "2022", "revenue": 100.0, "eps": 2.0}],
                                        "surprises": [], "next_date": "2024-11-20"})
    valuation_history = ss.build_valuation_history(current=32.5, history=[18.0, 35.0, 26.0, 22.0, 30.0])
    dividends = (ss.build_dividends({"ex_date": "2024-05-10",
                                     "history": [{"date": "2024-05-10", "dividend": 0.1}]},
                                    dividend_yield=0.012, payout_ratio=0.25)
                 if with_dividend else ss.build_dividends(None))
    ownership = (ss.build_ownership(insider={"buy_count": 8, "sell_count": 3, "buy_volume": 1000.0,
                                             "sell_volume": 400.0},
                                    institutional={"investors": 2200, "investors_prev": 2000})
                 if with_ownership else ss.build_ownership(insider=None, institutional=None))
    checklist = sc.evaluate_checklist(data)

    collector = gl.TermCollector()
    gl.register_report_terms(collector, data=data, key_figures=key_figures, comparison=comparison,
                             technicals=technicals, five_year=five_year, dividends=dividends,
                             ownership=ownership, earnings=earnings, valuation_history=valuation_history,
                             checklist=checklist)
    return collector


# --- §13.8 both directions ---------------------------------------------------


def test_every_marked_term_has_a_definition():
    collector = _full_report_terms()
    known, missing = gl.build_glossary(collector.terms)
    assert missing == []                                   # direction: no orphan markers
    assert {e.key for e in known} == collector.terms       # page == marked terms


def test_rich_report_marks_expected_terms():
    terms = _full_report_terms().terms
    for expected in ("composite", "percentile", "upside", "target", "dispersion", "beta",
                     "r_squared", "consensus", "pe", "forward_pe", "roe", "net_margin",
                     "ev_ebitda", "rebased", "correlation", "drawdown", "rsi", "macd",
                     "sma_200", "momentum_12_1", "week_52_position", "revenue", "eps",
                     "dividend_yield", "insider", "institutional"):
        assert expected in terms, expected


def test_absent_metrics_are_not_defined_no_orphans():
    """A non-payer / no-ownership report must not define those terms."""
    terms = _full_report_terms(with_dividend=False, with_ownership=False).terms
    assert "dividend_yield" not in terms
    assert "payout_ratio" not in terms
    assert "insider" not in terms
    assert "institutional" not in terms
    # app-wide term never used by a stock report stays out of its glossary page
    assert "active_share" not in terms


def test_missing_definition_is_flagged():
    known, missing = gl.build_glossary({"beta", "not_a_real_term"})
    assert missing == ["not_a_real_term"]
    assert [e.key for e in known] == ["beta"]


def test_build_glossary_sorted_by_term():
    known, _ = gl.build_glossary({"beta", "rsi", "composite", "drawdown"})
    terms = [e.term for e in known]
    assert terms == sorted(terms, key=str.lower)


# --- definitions quality ------------------------------------------------------


def test_all_definitions_present_and_clean():
    assert len(gl.GLOSSARY) >= 30
    for key, entry in gl.GLOSSARY.items():
        assert entry.definition.strip()
        assert check_compliance(entry.definition) == [], f"{key}: {check_compliance(entry.definition)}"
        assert check_compliance(entry.term) == []
        # plain-language: at most two sentences
        assert entry.definition.count(".") <= 2, key


def test_mark_returns_display_term():
    c = gl.TermCollector()
    assert c.mark("beta") == "Beta"
    assert "beta" in c.terms
    assert c.mark("unknown_key") == "unknown_key"          # graceful for undefined


# --- app-wide glossary bridge + fund-metric terms ----------------------------

def test_fund_metric_terms_present_and_clean():
    from fund_analyzer.report.narrative import check_compliance
    for key in ("effective_n", "hhi", "tracking_error", "alpha", "beta", "dispersion", "upside"):
        assert key in gl.GLOSSARY
        assert check_compliance(gl.GLOSSARY[key].definition) == []


def test_api_glossary_bridge_returns_all_terms():
    from fund_analyzer.api import Api
    r = Api().glossary()
    assert r["ok"] is True
    assert set(r["data"]) == set(gl.GLOSSARY)          # single source, no subset/drift
    assert r["data"]["beta"]["term"] == "Beta"
    assert "definition" in r["data"]["beta"]


# --- fund-report glossary (§10, fund side) -----------------------------------

def _fund_report_data():
    """A representative computed fund-report dict, enough to exercise the
    fund term-collector across dashboard / risk / attribution / turnover."""
    class _Reg:
        beta, r_squared, alpha_annual = 1.22, 0.88, 0.014

    class _Risk:
        volatility, max_drawdown, tracking_error = 0.215, -0.35, 0.083
        sharpe, sortino, information_ratio = 0.54, 0.55, 0.39
        up_capture, down_capture = 1.28, 1.28
        var_historical_95, var_historical_99, var_normal_95 = 0.037, 0.049, 0.039

    return {
        "primary_benchmark": "VTI",
        "analysis": {"blended_upside": 0.369, "coverage": 0.45,
                     "effective_n": 9.0, "hhi": 0.0225},
        "conclusion_metrics": {"dispersion_label": "wide"},
        "regressions": {"VTI": _Reg()},
        "risk": {"VTI": _Risk()},
        "returns": [{"window": "1Y", "active": {"VTI": 0.035}}],
        "charts": {"performance": "iVBOR"},
        "attribution": {"top_contributors": [{"symbol": "MU", "contribution": 0.4}]},
        "active": {"active_share": 0.42, "suppressed": False, "fund_expense": 0.0018},
        "bubble_map": {"points": []},
        "quality_matrix": {"available": True},
        "turnover": {"reported_ratio": 0.0, "dashboard_line": "…",
                     "latest": {"interval_label": "…"}},
    }


def test_fund_report_glossary_two_way_sync():
    """Every marked fund term has a definition, and the marked set is exactly
    the fund-metric terms the report renders (no drift, no orphans)."""
    c = gl.TermCollector()
    gl.register_fund_report_terms(c, _fund_report_data())
    known, missing = gl.build_glossary(c.terms)
    assert missing == []
    assert {e.key for e in known} == c.terms
    # the fund-specific metrics all appear
    for key in ("upside", "coverage", "beta", "r_squared", "alpha", "volatility",
                "drawdown", "tracking_error", "sharpe", "sortino", "information_ratio",
                "capture", "value_at_risk", "active_return", "effective_n", "hhi",
                "active_share", "expense_ratio", "contribution", "correlation",
                "composite", "turnover", "weight_drift"):
        assert key in c.terms, key


def test_fund_glossary_absent_metrics_not_defined():
    """A minimal report (no risk table, no attribution, no turnover) must not
    define those terms — the page mirrors what actually rendered."""
    c = gl.TermCollector()
    gl.register_fund_report_terms(c, {
        "primary_benchmark": "VTI",
        "analysis": {"blended_upside": 0.1, "coverage": 0.5},
        "regressions": {}, "risk": {}, "returns": [], "charts": {},
    })
    for absent in ("sharpe", "sortino", "value_at_risk", "capture", "contribution",
                   "turnover", "active_share", "expense_ratio"):
        assert absent not in c.terms, absent


def test_fund_report_renders_glossary_section():
    """The rendered fund HTML carries a Glossary section whose data-term markers
    pair one-to-one with the computed glossary entries."""
    import re
    from fund_analyzer.report import builder as fb

    data = _fund_report_data()
    data.update(fund="QQQ", generated_at="2026-07-30")
    # drive the real collector the way compute_report does
    collector = gl.TermCollector()
    gl.register_fund_report_terms(collector, data)
    built, _ = gl.build_glossary(collector.terms)
    data["glossary"] = [{"key": e.key, "term": e.term, "definition": e.definition} for e in built]

    html = "".join(fb._render_glossary(data))
    assert "id='glossary'" in html
    markers = set(re.findall(r"data-term='([^']+)'", html))
    assert markers == {e["key"] for e in data["glossary"]}
