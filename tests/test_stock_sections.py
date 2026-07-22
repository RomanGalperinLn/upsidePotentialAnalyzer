"""Phase 4 tests (§13.5, §13.6) — comparison / peers / key figures / earnings /
technicals / 5y history / dividends / ownership. Offline, deterministic.

§13.5: peer-median over available cells (count shown); disclosed selection;
sector-ETF mapping; rebase math; truncated-history disclosure.
§13.6: n/a discipline (negative earnings, missing fields); 52w-position math;
valuation-vs-own-history degrade path; next-earnings-date rendering.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from fund_analyzer import stock_sections as ss
from fund_analyzer.report.narrative import check_compliance

SECTOR_MAP = json.load(open("fund_analyzer/data/benchmark_matrix.json"))["sector"]

IDX = pd.bdate_range("2019-01-01", periods=1500)


def _series(seed, drift=0.0004, vol=0.02):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, len(IDX))), index=IDX)


# --- §13.5 sector ETF mapping -------------------------------------------------


def test_sector_etf_mapping():
    assert ss.resolve_sector_etf("Technology", SECTOR_MAP)["proxy"] == "XLK"
    assert ss.resolve_sector_etf("Financial Services", SECTOR_MAP)["proxy"] == "XLF"
    assert ss.resolve_sector_etf("Health Care", SECTOR_MAP)["proxy"] == "XLV"
    assert ss.resolve_sector_etf("Real Estate", SECTOR_MAP)["proxy"] == SECTOR_MAP["real_estate"]["proxy"]
    assert ss.resolve_sector_etf(None, SECTOR_MAP) is None
    assert ss.resolve_sector_etf("Nonsense Sector", SECTOR_MAP) is None


# --- §13.5 comparison + rebase math ------------------------------------------


def test_comparison_rebases_each_series_to_100():
    comp = ss.build_comparison(
        symbol="NVDA", symbol_prices=_series(1), benchmark_prices=_series(2),
        sector_prices=_series(3), benchmark_symbol="SPY", sector_symbol="XLK", window="1Y")
    reb = comp["rebased"]
    assert reb["order"] == ["NVDA", "SPY", "XLK"]
    for key in reb["order"]:
        assert reb[key][0] == 100.0            # rebased to 100 at the window start
    assert comp["benchmark"]["symbol"] == "SPY" and comp["benchmark"]["beta"] is not None
    assert comp["sector"]["symbol"] == "XLK"
    assert -1.0 <= comp["benchmark"]["correlation"] <= 1.0


def test_comparison_degrades_without_sector():
    comp = ss.build_comparison(
        symbol="X", symbol_prices=_series(1), benchmark_prices=_series(2),
        sector_prices=None, benchmark_symbol="SPY", sector_symbol=None, window="1Y")
    assert comp["sector"]["symbol"] is None and comp["sector"]["beta"] is None
    assert comp["rebased"]["order"] == ["X", "SPY"]


# --- §13.5 peer table ---------------------------------------------------------

OWN = {"symbol": "NVDA", "forward_pe": 32.5, "pb": 45.0, "ev_ebitda": 40.0,
       "roe": 0.90, "net_margin": 0.45, "revenue_growth": 0.60, "dividend_yield": 0.0004}
PEERS = [
    {"symbol": "AMD", "forward_pe": 22.0, "pb": 4.0, "ev_ebitda": 25.0, "roe": 0.15,
     "net_margin": 0.10, "revenue_growth": 0.10, "dividend_yield": 0.0},
    {"symbol": "INTC", "forward_pe": 18.0, "pb": 1.2, "ev_ebitda": None, "roe": 0.03,
     "net_margin": 0.02, "revenue_growth": -0.10, "dividend_yield": 0.015, "is_adr": False},
    {"symbol": "TSM", "forward_pe": 20.0, "pb": 6.0, "ev_ebitda": 12.0, "roe": 0.28,
     "net_margin": 0.38, "revenue_growth": 0.08, "dividend_yield": 0.014, "is_adr": True},
    {"symbol": "AVGO", "forward_pe": 24.0, "pb": 9.0, "ev_ebitda": 20.0, "roe": 0.30,
     "net_margin": 0.25, "revenue_growth": 0.08, "dividend_yield": 0.018},
]


def test_peer_median_over_available_cells_with_count():
    tbl = ss.build_peer_table(own=OWN, peers=PEERS,
                              selection_method="Provider peers endpoint (FMP).")
    # ev_ebitda has one missing cell (INTC) → median over 3, count 3
    assert tbl["counts"]["ev_ebitda"] == 3
    assert tbl["median"]["ev_ebitda"]["value"] == 20.0        # median of [25,12,20]
    assert tbl["counts"]["forward_pe"] == 4
    assert tbl["median"]["forward_pe"]["value"] == 21.0       # median of [22,18,20,24]
    # missing cell renders n/a, not a fabricated number
    intc = next(r for r in tbl["peers"] if r["symbol"] == "INTC")
    assert intc["cells"]["ev_ebitda"]["str"] == "n/a"


def test_peer_selection_method_disclosed_and_adr_flagged():
    tbl = ss.build_peer_table(own=OWN, peers=PEERS, selection_method="Largest same-sector names within coverage.")
    assert tbl["selection_method"] == "Largest same-sector names within coverage."
    assert tbl["has_adr"] is True
    assert next(r for r in tbl["peers"] if r["symbol"] == "TSM")["is_adr"] is True


# --- §13.5 five-year history + truncation ------------------------------------


def test_five_year_rebased_and_drawdown():
    fy = ss.build_five_year(symbol="NVDA", symbol_prices=_series(1), benchmark_prices=_series(2),
                            sector_prices=_series(3), benchmark_symbol="SPY", sector_symbol="XLK")
    assert fy["truncated"] is False                     # ~6y of data covers 5y
    assert fy["rebased"]["NVDA"][0] == 100.0
    assert all(v <= 0.0 + 1e-9 for v in fy["drawdown"]["values"])   # drawdowns are ≤ 0
    assert "dividend-adjusted" in fy["basis_note"]


def test_short_history_truncation_disclosed():
    short = _series(1).iloc[-300:]                       # ~1.2y only
    fy = ss.build_five_year(symbol="X", symbol_prices=short, benchmark_prices=None,
                            sector_prices=None, benchmark_symbol=None, sector_symbol=None, window="5Y")
    assert fy["truncated"] is True
    assert fy["truncation_note"] == ss.TRUNCATED_NOTE


# --- §13.6 key figures n/a discipline ----------------------------------------

METRICS = {"market_cap": 3.2e12, "enterprise_value": 3.3e12, "pe": 55.0, "forward_pe": 32.5,
           "peg": 1.8, "pb": 45.0, "ps": 30.0, "ev_ebitda": 40.0, "gross_margin": 0.72,
           "operating_margin": 0.55, "net_margin": 0.45, "roe": 0.90, "roa": 0.40,
           "debt_equity": 0.20, "current_ratio": 3.5, "fcf_yield": 0.02,
           "revenue_growth": 0.60, "eps_growth": 0.70, "dividend_yield": 0.0004,
           "payout_ratio": 0.02, "beta": 1.7, "avg_volume": 4.5e8, "shares_outstanding": 2.5e10}


def test_key_figures_full_list_present():
    kf = ss.build_key_figures(metrics=METRICS, eps_ttm=5.0, as_of="2024-06-30")
    keys = {f["key"] for f in kf["figures"]}
    for expected in ("market_cap", "enterprise_value", "pe", "forward_pe", "peg", "pb", "ps",
                     "ev_ebitda", "gross_margin", "operating_margin", "net_margin", "roe", "roa",
                     "debt_equity", "current_ratio", "fcf_yield", "revenue_growth", "eps_growth",
                     "dividend_yield", "payout_ratio", "beta", "avg_volume", "shares_outstanding"):
        assert expected in keys
    pe = next(f for f in kf["figures"] if f["key"] == "pe")
    assert pe["str"] == "55.0×"


def test_negative_earnings_multiples_are_na_with_note():
    kf = ss.build_key_figures(metrics=METRICS, eps_ttm=-1.5)
    assert kf["negative_earnings"] is True
    for key in ("pe", "forward_pe", "peg", "ev_ebitda"):
        fig = next(f for f in kf["figures"] if f["key"] == key)
        assert fig["str"] == "n/a" and fig["note"] == ss.NEGATIVE_MULTIPLE_NOTE
    # non-earnings figures untouched
    assert next(f for f in kf["figures"] if f["key"] == "market_cap")["str"] != "n/a"


def test_missing_field_renders_na():
    kf = ss.build_key_figures(metrics={"market_cap": 1e9}, eps_ttm=2.0)
    assert next(f for f in kf["figures"] if f["key"] == "roe")["str"] == "n/a"


def test_52_week_position_arithmetic():
    kf = ss.build_key_figures(metrics=METRICS, eps_ttm=5.0,
                              week52={"high": 260.0, "low": 150.0, "current": 205.0})
    w = kf["week52"]
    assert w["position"] == (205.0 - 150.0) / (260.0 - 150.0)
    assert w["position_str"] == "50%"


def test_next_earnings_date_rendered():
    kf = ss.build_key_figures(metrics=METRICS, eps_ttm=5.0, next_earnings_date="2024-11-20")
    assert kf["next_earnings_date"] == "2024-11-20"


# --- §13.6 earnings block + valuation history --------------------------------


def test_earnings_block_series_and_surprises():
    earn = {"history": [{"date": "2020", "revenue": 100.0, "eps": 1.0},
                        {"date": "2021", "revenue": 200.0, "eps": 2.0}],
            "surprises": [{"date": "2024-08", "actual": 1.4, "estimated": 1.25}],
            "next_date": "2024-11-20"}
    blk = ss.build_earnings_block(earn)
    assert blk["available"] is True
    assert [r["value"] for r in blk["revenue_series"]] == [100.0, 200.0]
    assert blk["surprises"][0]["surprise_pct"] == (1.4 / 1.25 - 1.0)
    assert blk["next_date"] == "2024-11-20"


def test_earnings_block_absent_degrades():
    blk = ss.build_earnings_block(None)
    assert blk["available"] is False and "requires a data provider" in blk["note"]


def test_valuation_history_and_degrade():
    vh = ss.build_valuation_history(current=24.0, history=[18.0, 35.0, 26.0, 22.0, 30.0])
    assert vh["available"] is True
    assert (vh["low"], vh["high"], vh["median"]) == (18.0, 35.0, 26.0)
    assert "18.0×–35.0×" in vh["summary"] and "median 26.0×" in vh["summary"]
    degraded = ss.build_valuation_history(current=24.0, history=[26.0])
    assert degraded["available"] is False and "peers only" in degraded["note"]


# --- §9 dividends & ownership -------------------------------------------------


def test_dividends_non_payer_explicit():
    d = ss.build_dividends(None, dividend_yield=None)
    assert d["pays"] is False and d["summary"] == "Does not pay a dividend."


def test_dividends_payer_streak_and_exdate():
    hist = {"ex_date": "2024-05-10",
            "history": [{"date": "2024-05-10", "dividend": 0.10}, {"date": "2023-05-10", "dividend": 0.09},
                        {"date": "2022-05-10", "dividend": 0.08}]}
    d = ss.build_dividends(hist, dividend_yield=0.012, payout_ratio=0.25)
    assert d["pays"] is True and d["streak_years"] == 3
    assert d["ex_date"] == "2024-05-10"
    assert "Yields 1.2%" in d["summary"]


def test_ownership_reuses_lag_caveats():
    own = ss.build_ownership(
        insider={"buy_count": 8, "sell_count": 3, "buy_volume": 1000.0, "sell_volume": 400.0, "as_of": "2024-06"},
        institutional={"investors": 2200, "investors_prev": 2000, "quarter": "2024Q1"})
    assert own["insider"]["available"] is True and own["insider"]["net_value"] == 600.0
    assert "lag" in own["insider"]["note"]
    assert own["institutional"]["qoq"] == (2200 - 2000) / 2000
    assert "rose" in own["institutional"]["summary"] and "45-day" in own["institutional"]["note"]


# --- compliance sweep over all generated prose -------------------------------


def test_all_section_prose_is_banned_phrase_clean():
    tech = ss.build_technicals(_series(1))
    comp = ss.build_comparison(symbol="NVDA", symbol_prices=_series(1), benchmark_prices=_series(2),
                               sector_prices=_series(3), benchmark_symbol="SPY", sector_symbol="XLK", window="1Y")
    own = ss.build_ownership(insider={"buy_count": 8, "sell_count": 3, "buy_volume": 1000.0, "sell_volume": 400.0},
                             institutional={"investors": 2200, "investors_prev": 2000})
    div = ss.build_dividends({"ex_date": "2024-05-10", "history": [{"date": "2024-05-10", "dividend": 0.1}]},
                             dividend_yield=0.012, payout_ratio=0.25)
    vh = ss.build_valuation_history(current=24.0, history=[18.0, 35.0, 26.0])
    blob = " ".join([*tech["sentences"], comp["note"], own["insider"]["summary"],
                     own["insider"]["note"], own["institutional"]["summary"],
                     own["institutional"]["note"], div["summary"], vh["summary"]])
    assert check_compliance(blob) == []
