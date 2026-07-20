"""Report builder / narrative / charts tests (§16) — offline, deterministic."""

from __future__ import annotations

import re

import pandas as pd
import pytest

from fund_analyzer.benchmarks import Benchmark
from fund_analyzer.engine import estimate_report_calls
from fund_analyzer.providers.marketdata import resolve_yield
from fund_analyzer.report import builder, charts
from fund_analyzer.report.narrative import (
    BANNED_PHRASES,
    build_conclusion,
    check_compliance,
    render_conclusion_text,
)


def _prices(n=300, start=100.0, step=0.4, seed_offset=0.0) -> pd.Series:
    index = pd.bdate_range(end="2026-07-17", periods=n)
    values = [start + i * step + ((i + seed_offset) % 7) for i in range(n)]
    return pd.Series(values, index=index)


def _bundle(**overrides):
    rows_ext = [
        {"symbol": "AAA", "weight": 0.30, "price": 100.0, "target": 120.0,
         "upside": 0.20, "n_analysts": 20, "flags": [], "sector": "Technology",
         "target_low": 90.0, "target_high": 150.0, "dispersion": 0.5},
        {"symbol": "BBB", "weight": 0.20, "price": 50.0, "target": 55.0,
         "upside": 0.10, "n_analysts": 2, "flags": ["few-analysts"],
         "sector": "Technology", "target_low": 45.0, "target_high": 70.0,
         "dispersion": 0.45},
    ]
    bundle = {
        "fund": "TEST",
        "generated_at": "2026-07-20 12:00",
        "analysis": {
            "fund": "TEST", "rows_ext": rows_ext,
            "rows": [(r["symbol"], r["weight"], r["price"], r["target"], r["upside"]) for r in rows_ext],
            "blended_upside": 0.16, "coverage": 0.50, "top_n_weight": 0.50,
            "unanalyzed_tail": 0.50, "effective_n": 1.9, "hhi": 0.13,
            "holdings_source": "issuer file (test)", "holdings_as_of": "2026-07-17",
            "warnings": [], "target_stats_used": ["median"],
        },
        "signals": {"available": False, "reason": "not fetched"},
        "fund_meta": {"name": "Test Fund", "category": "Large Blend",
                      "sector_weights": {"technology": 0.8, "energy": 0.2}},
        "benchmarks": [Benchmark("SPY", "broad US large-cap reference", "broad")],
        "history": {
            "TEST": {"total_return": _prices(), "price": _prices(), "as_of": "2026-07-17",
                     "currency": "USD"},
            "SPY": {"total_return": _prices(step=0.25, seed_offset=2), "as_of": "2026-07-17"},
        },
        "holding_history": {
            "AAA": {"total_return": _prices(step=0.5, seed_offset=1)},
            "BBB": {"total_return": _prices(step=0.3, seed_offset=3)},
        },
        "fundamentals": {
            "AAA": {"pe_forward": 20.0, "pe_trailing": 25.0, "pb": 5.0, "roe": 0.30,
                    "roa": 0.15, "equity_to_assets": 0.5, "net_margin": 0.22,
                    "debt_equity": 0.8, "sector": "Technology", "ev_ebitda": 18.0},
            "BBB": {"pe_forward": 100.0, "pe_trailing": None, "pb": 3.0, "roe": -2.0,
                    "roa": 0.05, "equity_to_assets": None, "net_margin": 0.05,
                    "debt_equity": 1.4, "sector": "Technology", "ev_ebitda": 30.0},
        },
        "dividends": {
            "AAA": {"trailing_12m": 2.0, "indicated_annual": 2.2, "yield": 0.022,
                    "payout_ratio": 0.3, "growth_years": 5, "indicated_source": "declared"},
            "BBB": {"trailing_12m": 0.0, "indicated_annual": 0.0, "yield": 0.0,
                    "indicated_source": "non-payer"},
            "TEST": {"yield": 0.015},
        },
        "benchmark_meta": {"SPY": {"sector_weights": {"technology": 0.35, "energy": 0.05}}},
        "benchmark_fundamentals": {"SPY": {"pe_forward": 22.0, "pb": 4.0, "roe": 0.18}},
        "config": {"perf_window": "1Y", "return_frequency": "weekly",
                   "risk_free_annual": 0.04, "var_horizon_days": 5, "chart_dpi": 60},
    }
    bundle.update(overrides)
    return bundle


@pytest.fixture(scope="module")
def computed():
    return builder.compute_report(_bundle())


@pytest.fixture(scope="module")
def rendered(computed):
    return builder.render_html(computed)


class TestComputeReport:
    def test_core_blocks_present(self, computed):
        for key in ("returns", "regressions", "risk", "scenarios", "weighted",
                    "holding_betas", "correlation", "conclusion", "charts"):
            assert key in computed, key

    def test_beta_and_r2_computed(self, computed):
        regression = computed["regressions"]["SPY"]
        assert regression.beta is not None
        assert regression.r_squared is not None

    def test_every_holding_has_a_beta_entry(self, computed):
        assert set(computed["holding_betas"]) == {"AAA", "BBB"}
        for entry in computed["holding_betas"].values():
            assert "beta_benchmark" in entry and "beta_fund" in entry

    def test_short_history_holding_flagged_not_invented(self):
        bundle = _bundle()
        bundle["holding_history"]["BBB"] = {"total_return": _prices(n=5)}
        data = builder.compute_report(bundle)
        entry = data["holding_betas"]["BBB"]
        assert entry["beta_benchmark"] is None
        assert "insufficient" in entry["note"]

    def test_pe_uses_weighted_harmonic_not_mean(self, computed):
        metric = computed["weighted"]["pe_forward"]
        # 0.30 @ 20 and 0.20 @ 100 → harmonic = 0.5 / (0.3/20 + 0.2/100) = 29.41
        assert metric.value == pytest.approx(0.5 / (0.30 / 20 + 0.20 / 100))
        assert metric.value == pytest.approx(29.41, abs=0.01)
        assert metric.method == "weighted harmonic mean"
        naive = (20.0 + 100.0) / 2
        assert abs(metric.value - naive) > 20

    def test_negative_equity_roe_excluded_and_disclosed(self, computed):
        roe = computed["weighted"]["roe"]
        assert roe.value == pytest.approx(0.30)  # only AAA
        assert "BBB" in roe.excluded_symbols

    def test_non_payer_dilutes_yield_not_excluded(self, computed):
        # AAA 2.2% at 0.30, BBB 0% at 0.20 → 0.022*0.3/0.5 = 1.32%
        assert computed["weighted_yield"].value == pytest.approx(0.0132)
        assert computed["income_per_10k"] == pytest.approx(132.0)

    def test_scenario_table_is_beta_times_grid(self, computed):
        beta = computed["regressions"]["SPY"].beta
        for row in computed["scenarios"]["SPY"]:
            assert row["fund_move"] == pytest.approx(beta * row["index_move"])

    def test_all_nine_charts_render(self, computed):
        assert len(computed["charts"]) == 9
        for name, encoded in computed["charts"].items():
            assert isinstance(encoded, str) and len(encoded) > 100, name

    def test_missing_data_yields_placeholder_not_crash(self):
        bundle = _bundle()
        bundle["history"] = {}  # no price history at all
        bundle["holding_history"] = {}
        data = builder.compute_report(bundle)
        assert data["charts"]["performance"]  # placeholder image, not an exception
        assert data["regressions"] == {}


class TestRenderHtml:
    def test_self_contained_no_external_requests(self, rendered):
        assert not re.search(r"https?://", rendered)
        external = re.findall(r'(?:src|href)="(?!data:|#)([^"]+)"', rendered)
        assert external == []

    def test_charts_are_base64_embedded(self, rendered):
        assert rendered.count("src=\"data:image/png;base64,") == 9

    def test_all_sections_and_toc(self, rendered):
        for section in builder.SECTIONS:
            assert f"id='{section}'" in rendered, section
            assert f'href="#{section}"' in rendered

    def test_disclaimer_verbatim(self, rendered):
        from fund_analyzer.report.templates import DISCLAIMER

        assert DISCLAIMER.split(".")[0] in rendered

    def test_print_css_rules_present(self, rendered):
        assert "@media print" in rendered
        assert "display: table-header-group" in rendered  # repeating headers
        assert "break-inside: avoid" in rendered

    def test_benchmark_rationale_printed(self, rendered):
        assert "broad US large-cap reference" in rendered

    def test_section_toggle_omits_sections(self, computed):
        partial = builder.render_html(computed, sections=["dashboard", "conclusion"])
        assert "id='dashboard'" in partial
        assert "id='holdings'" not in partial
        assert "id='sources'" not in partial

    def test_provenance_table_has_sources_and_formulas(self, rendered):
        assert "Sources &amp; methodology" in rendered
        assert "weighted harmonic mean" in rendered
        assert "Refinitiv/LSEG" in rendered  # honest target attribution
        assert "45 days" in rendered  # 13F lag disclosed

    def test_holdings_flag_legend(self, rendered):
        assert "insufficient price history" in rendered

    def test_determinism_modulo_timestamp(self, computed):
        first = builder.render_html(computed)
        second = builder.render_html(builder.compute_report(_bundle()))
        strip = lambda t: t.replace("2026-07-20 12:00", "T")  # noqa: E731
        assert strip(first) == strip(second)


class TestNarrative:
    def test_conclusion_has_no_banned_phrase(self, computed):
        text = render_conclusion_text(computed["conclusion"])
        assert check_compliance(text) == []

    def test_every_sentence_traces_to_a_metric(self, computed):
        metrics = computed["conclusion_metrics"]
        for sentence in computed["conclusion"]:
            assert sentence.metric in metrics
            assert metrics[sentence.metric] is not None

    def test_banned_phrases_detected(self):
        assert "buy" in check_compliance("You should buy this fund")
        assert "undervalued" in check_compliance("The fund looks undervalued")
        assert check_compliance("The fund returned 12% versus 10%.") == []

    def test_advisory_sentence_never_emitted(self):
        # Even if a metric label were adversarial, the guard drops the sentence.
        sentences = build_conclusion({"fund": "buy recommendation", "window": "1Y",
                                      "fund_return": 0.10})
        for sentence in sentences:
            assert check_compliance(sentence.text) == []

    def test_missing_metrics_skip_sentences_not_invent(self):
        assert build_conclusion({"fund": "X", "window": "1Y"}) == []

    def test_performance_sentence_carries_past_performance_note(self):
        sentences = build_conclusion({
            "fund": "X", "window": "1Y", "fund_return": 0.10,
            "benchmark_return": 0.08, "active_return": 0.02, "primary_benchmark": "SPY",
        })
        assert "Past performance does not indicate future results" in sentences[0].text

    def test_beta_sentence_qualifies_with_r2(self):
        sentences = build_conclusion({
            "fund": "X", "window": "1Y", "primary_benchmark": "SPY",
            "beta": 1.36, "r_squared": 0.83,
        })
        text = " ".join(s.text for s in sentences)
        assert "R²" in text and "explains" in text

    def test_banned_list_covers_core_verbs(self):
        for verb in ("buy", "sell", "hold", "should", "recommend"):
            assert verb in BANNED_PHRASES


class TestChartsAndCost:
    def test_placeholder_is_valid_png_base64(self):
        import base64

        encoded = charts.placeholder("T", "no data", dpi=50)
        assert base64.b64decode(encoded)[:4] == b"\x89PNG"

    def test_series_color_stable_for_fund(self):
        charts.reset_palette()
        assert charts.series_color("XLK", "XLK") == charts.FUND_COLOR
        first = charts.series_color("SPY", "XLK")
        assert charts.series_color("SPY", "XLK") == first

    def test_chart_bytes_deterministic(self):
        charts.reset_palette()
        one = charts.chart_scenarios("F", "B", [{"index_move": 0.1, "fund_move": 0.13}], 1.3, dpi=50)
        charts.reset_palette()
        two = charts.chart_scenarios("F", "B", [{"index_move": 0.1, "fund_move": 0.13}], 1.3, dpi=50)
        assert one == two  # no timestamps or randomness in the PNG

    def test_cost_estimator_matches_formula(self):
        assert estimate_report_calls(10, 2) == 10 * 3 + 2 * 2 + 3


class TestYieldUnits:
    """The 100× trap that made a tech fund report a 43% dividend yield."""

    def test_percent_field_divided(self):
        assert resolve_yield({"dividendYield": 0.32}, 333.74) == pytest.approx(0.0032)

    def test_etf_fraction_field_used_as_is(self):
        assert resolve_yield({"yield": 0.033, "dividendYield": 3.30}) == pytest.approx(0.033)

    def test_sub_one_percent_not_mistaken_for_fraction(self):
        # 0.42 means 0.42%, NOT 42% — the case a magnitude heuristic gets wrong.
        assert resolve_yield({"dividendYield": 0.42}) == pytest.approx(0.0042)

    def test_derived_from_rate_and_price(self):
        assert resolve_yield({"dividendRate": 4.0}, 100.0) == pytest.approx(0.04)

    def test_unreliable_trailing_is_last_resort(self):
        assert resolve_yield({"trailingAnnualDividendYield": 0.025}) == pytest.approx(0.025)

    def test_nothing_available(self):
        assert resolve_yield({}, None) is None
