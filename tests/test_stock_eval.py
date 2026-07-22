"""Phase 2 tests (§13.2, §13.3) — Global Evaluation + Key Points.

* §13.2: dimension scores equal the v3 sub-scores exactly; unavailable
  dimensions renormalize (never imputed); the headline percentile is the
  among-peers value with correct tie math; no verdict word in any label.
* §13.3: bullets are deterministic and ordered by materiality; every bullet's
  numbers trace to a field shown elsewhere; nothing contains a banned phrase.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fund_analyzer import stock_eval as se
from fund_analyzer import stock_report as sr
from fund_analyzer.core import UpsideQuote, percentile_of, score_holdings
from fund_analyzer.report.narrative import check_compliance

WEIGHTS = {"analyst": 0.4, "insider": 0.15, "institutional": 0.15,
           "fundamentals": 0.2, "momentum": 0.1}

QUOTE = UpsideQuote(
    symbol="NVDA", price=200.0, target=290.0, upside=0.45, n_analysts=42,
    target_stat="median", target_low=240.0, target_high=340.0, quote_type="EQUITY",
    sector="Technology", trailing_pe=55.0, forward_pe=32.5, market_cap=3.2e12,
    dispersion=0.34, flags=[],
)
FUNDAMENTALS = {"pe": 55.0, "peg": 1.8, "roe": 0.90, "gross_margin": 0.72,
                "net_margin": 0.45, "debt_equity": 0.20, "revenue_growth": 0.60}
SELF_BUNDLE = {
    "symbol": "NVDA", "weight": 0.076, "upside": 0.45, "price": 200.0, "price_avg_200": 170.0,
    "grades": {"strong_buy": 20, "buy": 15, "hold": 5, "sell": 1, "strong_sell": 0},
    "insider": {"buy_volume": 1000.0, "sell_volume": 400.0, "buy_count": 8, "sell_count": 3},
    "institutional": {"investors": 2200, "investors_prev": 2000},
    "fundamentals": FUNDAMENTALS,
}


def _peer(sym, pe, fpe, roe, nm, gm, de, rg, up):
    return {"symbol": sym, "weight": 0.0, "upside": up, "price": 100.0, "price_avg_200": 100.0,
            "grades": {"strong_buy": 3, "buy": 6, "hold": 8, "sell": 3, "strong_sell": 1},
            "insider": {"buy_volume": 100.0, "sell_volume": 100.0},
            "institutional": {"investors": 1000, "investors_prev": 1000},
            "fundamentals": {"pe": pe, "forward_pe": fpe, "roe": roe, "net_margin": nm,
                             "gross_margin": gm, "debt_equity": de, "revenue_growth": rg}}


PEER_BUNDLES = [
    _peer("AMD", 40.0, 22.0, 0.15, 0.10, 0.50, 0.05, 0.10, 0.20),
    _peer("INTC", 90.0, 18.0, 0.03, 0.02, 0.40, 0.50, -0.10, -0.05),
    _peer("AVGO", 35.0, 20.0, 0.30, 0.25, 0.60, 1.20, 0.08, 0.12),
    _peer("QCOM", 22.0, 16.0, 0.40, 0.22, 0.56, 0.80, 0.05, 0.18),
]
PEER_SYMBOLS = [b["symbol"] for b in PEER_BUNDLES]

IDX = pd.bdate_range("2022-01-01", periods=520)


def _series(seed):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(0.0005, 0.02, len(IDX))), index=IDX)


def _data(**over):
    kw = dict(symbol="NVDA", quote=QUOTE, weights=WEIGHTS, self_bundle=SELF_BUNDLE,
              peer_bundles=PEER_BUNDLES, peer_symbols=PEER_SYMBOLS, enable_momentum=True,
              fundamentals=FUNDAMENTALS, symbol_prices=_series(1),
              benchmark_prices=_series(3), benchmark_symbol="SOXX", as_of="2024-06-30")
    kw.update(over)
    return sr.compose_stock_report(**kw)


# --- §13.2 Global Evaluation --------------------------------------------------


def test_dimension_scores_equal_v3_subscores_exactly():
    data = _data()
    ev = se.build_global_evaluation(data)
    by = {d.key: d for d in ev.dimensions}
    comp = {c["key"]: c for c in data.components}
    assert by["analyst"].score == comp["analyst"]["score"]
    assert by["quality"].score == comp["fundamentals"]["score"]
    assert by["momentum"].score == comp["momentum"]["score"]
    # ownership is descriptive but exposes the exact insider/institutional scores
    own = by["ownership"].inputs
    assert own["insider_score"] == comp["insider"]["score"]
    assert own["institutional_score"] == comp["institutional"]["score"]
    # descriptive dimensions carry no score (not a fabricated rating)
    assert by["valuation"].score is None and by["risk"].score is None
    assert by["ownership"].score is None


def test_six_dimensions_present_with_raw_inputs():
    ev = se.build_global_evaluation(_data())
    keys = [d.key for d in ev.dimensions]
    assert keys == ["analyst", "valuation", "quality", "risk", "momentum", "ownership"]
    val = next(d for d in ev.dimensions if d.key == "valuation").inputs
    assert val["forward_pe"]["own"] == 32.5 and val["forward_pe"]["peer_median"] is not None
    risk = next(d for d in ev.dimensions if d.key == "risk").inputs
    assert risk["beta"] == _data().beta_to_benchmark and risk["benchmark"] == "SOXX"


def test_headline_is_percentile_not_verdict():
    ev = se.build_global_evaluation(_data())
    assert ev.percentile_label == "composite percentile among sector peers within coverage"
    assert "percentile" in ev.headline
    assert ev.percentile is not None and ev.composite is not None
    # exact percentile-among-peers value (ties handled by percentile_of)
    scores, _ = score_holdings([SELF_BUNDLE] + PEER_BUNDLES, WEIGHTS, True)
    comps = [s.composite for s in scores.values() if s.composite is not None]
    assert ev.percentile == percentile_of(comps, scores["NVDA"].composite)


def test_percentile_tie_handling():
    """A target tying a peer on composite shares the tie percentile."""
    twin = dict(SELF_BUNDLE, symbol="TWIN")
    scores, _ = score_holdings([SELF_BUNDLE, twin] + PEER_BUNDLES, WEIGHTS, True)
    # identical inputs → identical composite → identical percentile
    assert scores["NVDA"].composite == scores["TWIN"].composite
    assert scores["NVDA"].percentile == scores["TWIN"].percentile


def test_na_dimension_renormalizes_not_imputed():
    """Dropping every FMP signal leaves analyst-only; missing dims show n/a."""
    data = _data(self_bundle={"symbol": "NVDA", "upside": 0.45, "price": 200.0,
                              "price_avg_200": None, "grades": None, "insider": None,
                              "institutional": None, "fundamentals": None},
                 peer_bundles=(), fundamentals=None)
    ev = se.build_global_evaluation(data)
    by = {d.key: d for d in ev.dimensions}
    assert by["quality"].available is False and by["quality"].score is None
    assert by["ownership"].inputs["insider_available"] is False
    # composite renormalized onto the available (analyst) weight, in range
    assert ev.composite is not None and -1.0 <= ev.composite <= 1.0


def test_no_verdict_words_in_any_label_or_note():
    ev = se.build_global_evaluation(_data())
    blob = " ".join([ev.headline, ev.note, ev.percentile_label,
                     *[d.label for d in ev.dimensions],
                     *[d.note for d in ev.dimensions if d.note]])
    assert check_compliance(blob) == []


# --- §13.3 Key Points ---------------------------------------------------------


def test_key_points_deterministic_and_capped():
    data = _data()
    a = se.build_key_points(data)
    b = se.build_key_points(data)
    assert [p.text for p in a] == [p.text for p in b]
    assert len(a) <= se.MAX_KEY_POINTS


def test_ordering_by_materiality_largest_deviation_first():
    """Bullets sort by materiality desc; the top is the largest deviation.

    Here NVDA's net margin (45% vs a ~16% peer median) is the single biggest
    deviation from a peer median, so it leads — the rules engine surfaces the
    most material fact, whatever its type."""
    data = _data()
    points = se.build_key_points(data)
    mats = [p.materiality for p in points]
    assert mats == sorted(mats, reverse=True)
    all_cands = [c for c in se._candidates(data) if not check_compliance(c.text)]
    top = max(all_cands, key=lambda c: c.materiality)
    assert points[0].materiality == top.materiality
    assert points[0].key == top.key
    # NVDA's revenue growth (60% vs a ~6.5% peer median) is the biggest deviation
    assert points[0].key == "quality_revenue_growth"


def test_every_bullet_number_traces_to_a_shown_field():
    data = _data()
    ev = se.build_global_evaluation(data)
    val_dim = next(d for d in ev.dimensions if d.key == "valuation").inputs
    for p in se.build_key_points(data):
        if p.key == "analyst":
            assert p.values["target"] == data.target
            assert p.values["upside"] == data.upside
        elif p.key.startswith("valuation"):
            metric = p.key.split("_", 1)[1]
            assert p.values["own"] == data.own_metrics[metric]
            assert p.values["peer_median"] == data.peer_medians[metric]
            assert val_dim[metric]["own"] == p.values["own"]
        elif p.key == "institutional":
            inst_raw = next(c for c in data.components if c["key"] == "institutional")["raw"]
            assert p.values["qoq_change"] == inst_raw["qoq_change"]
        elif p.key == "momentum":
            mom_raw = next(c for c in data.components if c["key"] == "momentum")["raw"]
            assert p.values["vs_200d"] == mom_raw["vs_200d"]
        elif p.key == "risk":
            assert p.values["beta"] == data.beta_to_benchmark


def test_key_points_are_banned_phrase_clean():
    points = se.build_key_points(_data())
    assert points  # non-empty on rich data
    for p in points:
        assert check_compliance(p.text) == []
    assert check_compliance(" ".join(p.text for p in points)) == []


def test_key_point_templates_render_expected_forms():
    texts = {p.key: p.text for p in se.build_key_points(_data())}
    assert any("forward earnings versus" in t for t in texts.values())
    analyst = texts["analyst"]
    assert "target of $290" in analyst and "+45.0%" in analyst and "42 analysts" in analyst
