"""Phase 6 tests (§13.9, §13.10) — orchestration, rendering, degradation.

Fully offline via fake providers. Covers: fund-ticker redirect; no-FMP reduced
report (nothing fabricated); determinism modulo timestamp; the full-document
banned-phrase scan over rendered prose; zero external URLs; and two-way glossary
sync on the rendered HTML.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from fund_analyzer import stock_engine as eng
from fund_analyzer.core import UpsideQuote
from fund_analyzer.report import stock_builder as sb
from fund_analyzer.report.pdf import assert_offline

NOW = "2024-07-18T12:00:00+00:00"
IDX = pd.bdate_range("2019-01-01", periods=1600)


def _series(seed):
    r = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + r.normal(0.0004, 0.02, len(IDX))), index=IDX)


class FakeMarket:
    call_count = 0

    def get_price_history(self, sym):
        seed = {"NVDA": 1, "SPY": 2, "XLK": 3, "AMD": 5, "INTC": 6, "AVGO": 7, "QCOM": 8}.get(sym, 4)
        return {"total_return": _series(seed), "as_of": "2024-06-30"}

    def get_fund_meta(self, sym):
        return {"category": "Technology"}


class FakeQP:
    def get_quote(self, sym):
        return UpsideQuote(symbol=sym, price=200.0, target=290.0, n_analysts=42, target_stat="median",
                           target_low=240.0, target_high=340.0, quote_type="EQUITY", sector="Technology",
                           trailing_pe=55.0, forward_pe=32.5, market_cap=3.2e12, dispersion=0.34)


class FakeETFQP:
    def get_quote(self, sym):
        return UpsideQuote(symbol=sym, quote_type="ETF")


class UnavailableFMP:
    def available(self):
        return False


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


class FakeFMP:
    def available(self):
        return True

    def get_profile(self, s):
        return {"symbol": s, "name": "NVIDIA Corporation",
                "description": "NVIDIA Corporation provides graphics processors. It operates in two segments.",
                "logo_url": "https://img.example.com/NVDA.png", "exchange": "NASDAQ",
                "sector": "Technology", "industry": "Semiconductors", "market_cap": 3.2e12,
                "currency": "USD", "beta": 1.7, "avg_volume": 4.5e8, "shares_outstanding": 2.5e10,
                "is_etf": False, "is_fund": False}

    def get_logo_bytes(self, s, url=None):
        return PNG

    def get_peers(self, s):
        return ["AMD", "INTC", "AVGO", "QCOM"]

    def get_earnings(self, s):
        return {"history": [{"date": "2020-12-31", "revenue": 1.0e10, "eps": 1.0},
                            {"date": "2021-12-31", "revenue": 1.6e10, "eps": 2.0}],
                "surprises": [{"date": "2024-08-01", "actual": 1.4, "estimated": 1.25}],
                "next_date": "2024-11-20"}

    def get_key_metrics(self, s):
        return {"enterprise_value": 3.3e12, "pe": 55.0, "pb": 45.0, "ps": 30.0, "ev_ebitda": 40.0,
                "gross_margin": 0.72, "operating_margin": 0.55, "net_margin": 0.45, "roe": 0.9,
                "roa": 0.4, "debt_equity": 0.2, "current_ratio": 3.5, "fcf_yield": 0.02,
                "dividend_yield": 0.0004, "payout_ratio": 0.02, "as_of": "2024-06-30"}

    def get_dividends(self, s):
        return {"ex_date": "2024-05-10", "history": [{"date": "2024-05-10", "dividend": 0.1}]}

    _FUND = {"NVDA": {"pe": 55.0, "peg": 1.8, "roe": 0.9, "gross_margin": 0.72, "net_margin": 0.45,
                      "debt_equity": 0.2, "revenue_growth": 0.6, "forward_pe": 32.5},
             "AMD": {"pe": 40.0, "roe": 0.15, "net_margin": 0.10, "forward_pe": 22.0, "revenue_growth": 0.1},
             "INTC": {"pe": 90.0, "roe": 0.03, "net_margin": 0.02, "forward_pe": 18.0, "revenue_growth": -0.1},
             "AVGO": {"pe": 35.0, "roe": 0.30, "net_margin": 0.25, "forward_pe": 20.0, "revenue_growth": 0.08},
             "QCOM": {"pe": 22.0, "roe": 0.40, "net_margin": 0.22, "forward_pe": 16.0, "revenue_growth": 0.05}}

    def get_fundamentals(self, s):
        return dict(self._FUND.get(s, {"pe": 30.0, "roe": 0.2, "net_margin": 0.15}))

    def get_analyst_grades(self, s):
        strong = {"NVDA": {"strong_buy": 20, "buy": 15, "hold": 5, "sell": 1, "strong_sell": 0}}
        return strong.get(s, {"strong_buy": 3, "buy": 6, "hold": 8, "sell": 3, "strong_sell": 1})

    def get_insider_stats(self, s, months=6):
        return {"buy_volume": 1000.0, "sell_volume": 400.0, "buy_count": 8, "sell_count": 3}

    def get_institutional(self, s):
        return {"investors": 2200, "investors_prev": 2000}

    def get_quote(self, s):
        return {"price": 200.0, "price_avg_200": 170.0, "market_cap": 3.2e12, "target_median": 290.0}


def _build(fmp=None, qp=None, **kw):
    return eng.build_stock_report(
        "NVDA", market=FakeMarket(), quote_provider=qp or FakeQP(),
        fmp_client=fmp if fmp is not None else FakeFMP(), history_db=None,
        now=NOW, save_snapshot=False, **kw)


# --- §13.10 fund-ticker redirect ---------------------------------------------


def test_fund_ticker_redirects():
    rep = eng.build_stock_report("SPY", market=FakeMarket(), quote_provider=FakeETFQP(),
                                 fmp_client=UnavailableFMP(), now=NOW, save_snapshot=False)
    assert rep["kind"] == "redirect" and rep["to"] == "fund" and rep["ticker"] == "SPY"


# --- §13.9 degradation without FMP -------------------------------------------


def test_degraded_without_fmp_reduced_report_nothing_fabricated():
    rep = _build(fmp=UnavailableFMP())
    assert rep["kind"] == "stock" and rep["degraded"] is True
    assert rep["degraded_reasons"]
    # Yahoo-sourced analyst/price fields intact and verbatim
    assert rep["data"]["target"] == 290.0 and rep["data"]["price"] == 200.0
    assert rep["data"]["upside"] == 290.0 / 200.0 - 1.0
    # no fabricated peers/profile
    assert rep["peer_table"]["peers"] == []
    assert "No peer set available" in rep["peer_table"]["selection_method"]
    assert rep["data"]["name"] == "NVDA"          # profile absent → symbol, not invented
    # still renders offline and clean
    html = sb.render_stock_html(rep)
    assert_offline(html)
    assert sb.compliance_scan(html) == []


# --- full report with FMP ----------------------------------------------------


def test_full_report_all_sections_and_consistency():
    rep = _build()
    assert rep["degraded"] is False
    d = rep["data"]
    # analyst view verbatim from the shared quote (§13.1)
    assert d["target"] == 290.0 and d["upside"] == 290.0 / 200.0 - 1.0
    assert d["composite"] is not None and d["percentile"] is not None
    assert d["beta_to_benchmark"] is not None
    # sections populated
    assert rep["peer_table"]["peer_count"] == 4
    assert rep["evaluation"]["dimensions"][0]["key"] == "analyst"
    assert rep["key_figures"]["figures"]
    assert rep["earnings"]["available"] is True
    assert rep["glossary"]
    assert rep["charts"].get("comparison")        # base64 chart rendered
    assert rep["benchmark"]["symbol"] and rep["sector"]["proxy"] == "XLK"


def test_full_report_renders_offline_and_clean():
    html = sb.render_stock_html(_build())
    assert_offline(html)
    assert "http://" not in html and "https://" not in html   # zero external URLs
    assert sb.compliance_scan(html) == []


# --- §13.10 determinism modulo timestamp -------------------------------------


def _without(rep, *keys):
    out = {k: v for k, v in rep.items() if k not in keys}
    if "generated_at" in keys and isinstance(out.get("news"), dict):
        # The news block's fetch time is the same build clock under another
        # name (§B5: byte-equality *modulo timestamp*). The headline items
        # themselves stay in the comparison.
        out["news"] = {k: v for k, v in out["news"].items() if k != "fetched_at"}
    return out


def test_determinism_modulo_timestamp():
    a = _build()
    b = _build()
    # identical inputs + same `now` → identical payload (charts excluded: PNG bytes)
    assert _without(a, "charts") == _without(b, "charts")
    c = eng.build_stock_report("NVDA", market=FakeMarket(), quote_provider=FakeQP(),
                               fmp_client=FakeFMP(), now="2025-01-01T00:00:00+00:00", save_snapshot=False)
    assert c["generated_at"] != a["generated_at"]
    assert _without(a, "charts", "generated_at") == _without(c, "charts", "generated_at")


# --- §13.8 glossary two-way sync on the rendered HTML ------------------------


def test_glossary_two_way_sync_in_rendered_html():
    rep = _build()
    html = sb.render_stock_html(rep)
    rendered_terms = set(re.findall(r"data-term='([^']+)'", html))
    glossary_keys = {e["key"] for e in rep["glossary"]}
    assert rendered_terms == glossary_keys          # every marker has an entry & vice-versa
    # each definition's term label actually appears in the document
    for e in rep["glossary"]:
        assert e["term"] in html


# --- filename ----------------------------------------------------------------


def test_filename_format():
    assert sb.stock_report_filename("nvda", "2024-07-18") == "NVDA_2024-07-18_stock_report.html"
    assert sb.stock_report_filename("AAPL", "2024-07-18", "pdf") == "AAPL_2024-07-18_stock_report.pdf"


# --- CLI (offline, monkeypatched) --------------------------------------------


def test_cli_writes_html(monkeypatch, tmp_path):
    from fund_analyzer import __main__ as m
    from fund_analyzer import stock_engine

    def fake(ticker, **kw):
        return {"kind": "stock", "html": "<html><body>ok</body></html>", "symbol": "NVDA",
                "degraded": False, "filename_html": "NVDA_2024-07-18_stock_report.html",
                "filename_pdf": "NVDA_2024-07-18_stock_report.pdf", "report": {}}

    monkeypatch.setattr(stock_engine, "generate_stock_report", fake)
    out = tmp_path / "r.html"
    rc = m._stock_report_main(["NVDA", "--out", str(out)])
    assert rc == 0 and out.read_text() == "<html><body>ok</body></html>"


def test_cli_redirect_returns_2(monkeypatch, capsys):
    from fund_analyzer import __main__ as m
    from fund_analyzer import stock_engine

    monkeypatch.setattr(stock_engine, "generate_stock_report",
                        lambda ticker, **kw: {"kind": "redirect", "to": "fund", "ticker": "SPY",
                                              "reason": "SPY is a fund/ETF; showing the fund report instead."})
    rc = m._stock_report_main(["SPY"])
    assert rc == 2
    assert "fund/ETF" in capsys.readouterr().out


# --- differentiation check (transparency + honesty as the measurable edge) ----


def test_differentiation_transparency_and_honesty():
    rep = _build()
    html = sb.render_stock_html(rep)
    # transparency: the headline is a labeled percentile, not a rating; raw
    # inputs and provenance formulas are on the page; a glossary is present.
    assert "composite percentile among sector peers within coverage" in html
    assert "Provenance" in html and "Glossary" in html
    assert "Peer median" in html and "R²" in html
    assert "not a scoring system, rating, or recommendation" in html
    # honesty: no verdict/rating vocabulary and zero advisory phrases anywhere.
    low = sb.visible_text(html).lower()
    for verdict in ("star rating", "out of five", "buy rating", "sell rating",
                    "overweight", "underweight", "price target of our"):
        assert verdict not in low
    assert sb.compliance_scan(html) == []
    # a target of our own is never stated — only third-party consensus.
    assert "analyst" in low and "consensus" in low
