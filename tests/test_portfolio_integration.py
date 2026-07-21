"""Phase 8 tests (§12.9) — end-to-end orchestration on fake providers.

A fixture CSV → full analysis → serializable result, with determinism (two runs
byte-equal), the alignment/min-obs paths exercised, and look-through wired. No
network: price history and fund holdings come from deterministic fakes.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import portfolio_engine as pe

FIXTURE_CSV = """ticker,shares
AAPL,20
MSFT,15
XOM,30
QQQ,10
CASH,1000
"""

# QQQ's underlying holdings (for look-through); other tickers are direct.
QQQ_HOLDINGS = [
    {"symbol": "AAPL", "weight": 0.4},
    {"symbol": "MSFT", "weight": 0.35},
    {"symbol": "NVDA", "weight": 0.25},
]
SECTORS = {"AAPL": "Technology", "MSFT": "Technology", "NVDA": "Technology", "XOM": "Energy"}

# deterministic per-ticker return parameters (drift, vol, seed)
_PARAMS = {
    "AAPL": (0.0010, 0.018, 1), "MSFT": (0.0009, 0.016, 2), "XOM": (0.0004, 0.020, 3),
    "QQQ": (0.0008, 0.014, 4), "NVDA": (0.0015, 0.028, 5), "VTI": (0.0007, 0.012, 6),
}


def _price_history(symbol):
    p = _PARAMS.get(symbol.upper())
    if p is None:
        return None
    drift, vol, seed = p
    rng = np.random.RandomState(seed)
    idx = pd.bdate_range("2020-01-01", periods=900)          # ~3.5y daily
    rets = rng.normal(drift, vol, len(idx))
    return pd.Series(100 * np.cumprod(1 + rets), index=idx)


def _holdings_lookup(symbol):
    if symbol.upper() == "QQQ":
        return QQQ_HOLDINGS, True
    return None


def _sector_lookup(symbol):
    return SECTORS.get(symbol.upper())


def _run(**over):
    defaults = dict(freq="weekly", window="3y", min_obs=52, rf_annual=0.04,
                    resampling={"enabled": True, "B": 12, "block": 4, "seed": 777})
    defaults.update(over)
    settings = pe.PortfolioSettings(**defaults)
    return pe.run_portfolio_analysis(
        FIXTURE_CSV, settings, _price_history,
        holdings_lookup=_holdings_lookup, sector_lookup=_sector_lookup, as_of="2023-06-01")


class TestEndToEnd:
    def test_runs_and_has_all_sections(self):
        r = _run()
        assert r["ok"]
        for key in ("parsed", "provenance", "assets", "portfolio", "correlation",
                    "frontier", "named_portfolios", "cml", "efficiency_gap", "sml",
                    "look_through", "resampled_cloud", "whatif_inputs", "narrative",
                    "disclosures", "compliance"):
            assert key in r, key

    def test_named_portfolios_valid(self):
        r = _run()
        for name in ("current", "mvp", "tangency", "equal_weight"):
            w = r["named_portfolios"][name]["weights"]
            assert sum(w.values()) == pytest.approx(1.0, abs=1e-6)
            assert all(x >= -1e-6 for x in w.values())     # no shorts by default

    def test_frontier_monotone(self):
        pts = _run()["frontier"]["points"]
        for i in range(1, len(pts)):
            assert pts[i]["std"] >= pts[i - 1]["std"] - 1e-6

    def test_cash_excluded_and_disclosed(self):
        r = _run()
        tickers = [a["ticker"] for a in r["assets"]]
        assert "CASH" not in tickers                        # cash not a risky asset
        assert r["parsed"]["cash_weight"] > 0

    def test_lookthrough_diversification_gap(self):
        lt = _run()["look_through"]
        assert lt is not None
        # NVDA appears only via QQQ (not a direct line item)
        syms = {e["symbol"] for e in lt["exposures"]}
        assert "NVDA" in syms
        # QQQ overlaps direct AAPL/MSFT ⇒ look-through reveals HIDDEN concentration
        # (effective-N differs from the line-item count — the illusion, either way)
        assert lt["look_through_effective_n"] != pytest.approx(lt["line_item_effective_n"])
        assert lt["look_through_effective_n"] > 0 and lt["line_item_effective_n"] > 0
        # AAPL exposure combines a direct source and a via-QQQ source
        aapl = next(e for e in lt["exposures"] if e["symbol"] == "AAPL")
        assert {s["source"] for s in aapl["sources"]} == {"direct", "QQQ"}

    def test_whatif_inputs_serialized(self):
        wi = _run()["whatif_inputs"]
        n = len(wi["tickers"])
        assert len(wi["m"]) == n and len(wi["C"]) == n and len(wi["C"][0]) == n
        assert len(wi["betas"]) == n

    def test_sml_and_efficiency_line(self):
        r = _run()
        assert r["sml"] is not None and r["sml"]["assets"]
        # efficiency-gap line is descriptive & historical-sample framed
        line = r["efficiency_gap"]["line"]
        if line:
            assert "historical sample" in line

    def test_provenance_discloses_estimation(self):
        prov = _run()["provenance"]
        assert prov["frequency"] == "weekly"
        assert 0.0 <= prov["shrinkage_intensity"] <= 1.0
        assert prov["market_proxy"] == "VTI"               # US-listed → VTI
        assert prov["observations"] >= 52


class TestDeterminism:
    def test_two_runs_byte_equal(self):
        a = json.dumps(_run(), sort_keys=True, default=str)
        b = json.dumps(_run(), sort_keys=True, default=str)
        assert a == b

    def test_resampling_disabled_flag(self):
        r = _run(resampling={"enabled": False})
        assert r["resampled_cloud"] in (None, {"enabled": False})


class TestReport:
    def test_html_report_self_contained_and_clean(self):
        from fund_analyzer import portfolio_report
        from fund_analyzer.report.narrative import check_compliance

        html = portfolio_report.render_html(_run())
        assert html.startswith("<!doctype html>")
        assert "data:image/png;base64," in html          # charts embedded, not linked
        assert "http://" not in html and "https://" not in html  # no external requests
        # the generated summary narrative carries no banned phrases
        for sentence in _run().get("narrative", []):
            assert check_compliance(sentence) == []
        assert "not predictions or advice" in html       # the portfolio disclaimer

    def test_report_has_named_portfolios_and_lookthrough(self):
        from fund_analyzer import portfolio_report

        html = portfolio_report.render_html(_run())
        assert "Minimum-variance" in html and "Tangency" in html
        assert "look-through" in html.lower() and "diversification illusion" in html


class TestPolicies:
    def test_error_policy_on_short_window(self):
        # window so short the common history is < min_obs → error policy raises
        settings = pe.PortfolioSettings(freq="weekly", window="1m", min_obs=52,
                                        short_history_policy="error",
                                        resampling={"enabled": False})
        r = pe.run_portfolio_analysis(FIXTURE_CSV, settings, _price_history)
        # engine surfaces the refusal as a not-ok result rather than crashing
        assert r["ok"] is False or "error" in r
