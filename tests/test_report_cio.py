"""Phase 5 tests (§6.6) — report §4A upgrade + the differentiation check.

Builds a report bundle with the CIO-class data (active weights, bubble map,
quality matrix) offline and asserts the new dashboard cells, the four new
sections, provenance rows (active-share formula), conclusion sentences, and the
§4A.6 acceptance: transparency + honesty + decision-relevance + zero advice.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fund_analyzer import active_weights as aw
from fund_analyzer import visual_analytics as va
from fund_analyzer.benchmarks import Benchmark
from fund_analyzer.report import builder
from fund_analyzer.report.narrative import check_compliance

IDX = pd.bdate_range("2022-01-01", periods=520)


def _prices(seed):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.02, len(IDX))), index=IDX)


def _cio_bundle():
    rows_ext = [
        {"symbol": "AAA", "name": "Alpha", "weight": 0.40, "price": 100.0, "target": 130.0,
         "upside": 0.30, "n_analysts": 25, "flags": [], "sector": "Technology",
         "target_low": 110.0, "target_high": 160.0, "target_stat": "median", "dispersion": 0.4,
         "quote_type": "EQUITY"},
        {"symbol": "BBB", "name": "Beta", "weight": 0.35, "price": 50.0, "target": 55.0,
         "upside": 0.10, "n_analysts": 18, "flags": [], "sector": "Technology",
         "target_low": 48.0, "target_high": 65.0, "target_stat": "median", "dispersion": 0.3,
         "quote_type": "EQUITY"},
        {"symbol": "CCC", "name": "Gamma", "weight": 0.25, "price": 30.0, "target": 36.0,
         "upside": 0.20, "n_analysts": 12, "flags": [], "sector": "Energy",
         "target_low": 30.0, "target_high": 42.0, "target_stat": "mean", "dispersion": 0.5,
         "quote_type": "EQUITY"},
    ]
    bench_holdings = [{"symbol": "AAA", "weight": 0.20, "sector": "Technology"},
                      {"symbol": "BBB", "weight": 0.20, "sector": "Technology"},
                      {"symbol": "XOM", "weight": 0.60, "sector": "Energy"}]
    active = aw.compute_active_analysis(
        "TEST", "SPY", rows_ext, bench_holdings, benchmark_name="S&P 500",
        fund_as_of="2026-07-17", benchmark_as_of="2026-07-15",
        fund_expense=0.0095, benchmark_expense=0.0003, unanalyzed_tail=0.0).to_dict()
    prices = {"AAA": _prices(1), "BBB": _prices(2), "CCC": _prices(3)}
    bubble = va.compute_bubble_map(rows_ext, prices, _prices(9), window="1Y",
                                   frequency="weekly", min_obs=20).to_dict()
    matrix = va.compute_quality_matrix(
        rows_ext, {"AAA": 82.0, "BBB": 40.0, "CCC": 61.0},
        {"AAA": 0.30, "BBB": 0.25, "CCC": 0.28}).to_dict()
    return {
        "fund": "TEST", "generated_at": "2026-07-21 12:00",
        "analysis": {"fund": "TEST", "rows_ext": rows_ext,
                     "rows": [(r["symbol"], r["weight"], r["price"], r["target"], r["upside"]) for r in rows_ext],
                     "blended_upside": 0.22, "coverage": 0.9, "top_n_weight": 1.0,
                     "unanalyzed_tail": 0.0, "effective_n": 2.8, "hhi": 0.35,
                     "holdings_source": "issuer file (test)", "holdings_as_of": "2026-07-17",
                     "warnings": [], "target_stats_used": ["median", "mean"]},
        "fund_meta": {"name": "Test Fund", "category": "Large Blend",
                      "sector_weights": {"technology": 0.75, "energy": 0.25}},
        "benchmarks": [Benchmark("SPY", "broad US large-cap reference", "primary")],
        "history": {"TEST": {"total_return": _prices(1), "price": _prices(1), "as_of": "2026-07-17", "currency": "USD"},
                    "SPY": {"total_return": _prices(2), "as_of": "2026-07-17"}},
        "benchmark_meta": {"SPY": {"sector_weights": {"technology": 0.30, "energy": 0.05}}},
        "config": {"perf_window": "1Y", "return_frequency": "weekly",
                   "risk_free_annual": 0.04, "var_horizon_days": 5, "chart_dpi": 60},
        "active": active, "bubble_map": bubble, "quality_matrix": matrix,
    }


class TestSections:
    def test_all_four_new_sections_present(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        for section in ("Allocation vs benchmark", "Costs",
                        "Holdings: risk &amp; return map", "Holdings: composite vs risk"):
            assert section in html, section

    def test_dashboard_has_active_share_and_expense(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        assert "Active share vs SPY" in html and "Expense ratio vs SPY" in html
        assert "0.95%" in html and "0.03%" in html          # the expense pairing

    def test_provenance_has_active_share_formula(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        # §4A.3 — active share recomputable from the document
        assert "w_fund − w_benchmark" in html and "Active share" in html
        assert "/ 2 over the union" in html

    def test_conclusion_sentences_from_new_metrics(self):
        data = builder.compute_report(_cio_bundle())
        texts = [s.text for s in data["conclusion"]]
        joined = " ".join(texts)
        assert "Active share versus SPY" in joined
        assert "expense ratio" in joined.lower()
        for t in texts:                                     # every sentence compliant
            assert check_compliance(t) == [], t

    def test_charts_embedded_base64(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        assert html.count("data:image/png;base64,") >= 3   # bubble + matrix + active sectors


class TestDifferentiation:
    """§4A.6 — the measurable edge over an institutional PDF, pinned so it can't erode."""

    def test_differentiation_acceptance(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        # (a) active share WITH its formula in provenance
        assert "Σ|w_fund − w_benchmark| / 2" in html
        # (b) the fee pairing present
        assert "Expense ratio" in html and "0.95%" in html and "0.03%" in html
        # (c) at least one coverage/caveat disclosure in EACH new section — assert
        # each section's known caveat phrase is present in the document
        assert "shown, not proposed" in html                     # Allocation vs benchmark
        assert "compounding cost" in html                        # Costs
        assert "past performance, not a forecast" in html        # risk & return map
        assert "Coordinates, not verdicts" in html               # composite vs risk
        # (d) zero advisory phrases in the GENERATED content (the standing
        # disclaimer boilerplate legitimately says "not a recommendation" etc.,
        # exempt as everywhere in the codebase). Check every new string.
        data = builder.compute_report(_cio_bundle())
        generated = []
        generated += [s.text for s in data["conclusion"]]
        active = data["active"]
        generated += [active["summary_line"], active["active_share_read"], *active["caveats"]]
        generated += [data["bubble_map"]["subtitle"], data["bubble_map"]["caveat"], *data["bubble_map"]["caveats"]]
        generated += list(data["quality_matrix"]["quadrant_labels"].values())
        generated += [data["quality_matrix"]["caveat"], *data["quality_matrix"]["caveats"]]
        for text in generated:
            assert check_compliance(text) == [], text

    def test_no_advisory_or_proposal_language(self):
        html = builder.render_html(builder.compute_report(_cio_bundle()))
        for banned in ("proposal", "allocation proposal", "attractive", "should buy", "top pick"):
            assert banned not in html.lower(), banned
