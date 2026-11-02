"""Report builder / narrative / charts tests (v4.1 reduced scope) — offline."""

from __future__ import annotations

import re

import pandas as pd
import pytest

from fund_analyzer.benchmarks import Benchmark
from fund_analyzer.engine import estimate_report_calls
from fund_analyzer.report import builder, charts
from fund_analyzer.report.narrative import (
    BANNED_PHRASES,
    build_conclusion,
    check_compliance,
    render_conclusion_text,
)

#: Removed-content markers that must not appear anywhere in the reduced report
#: (§9.1). Chosen to avoid colliding with legitimate surviving text — the
#: mandated disclaimer contains the word "dividends", the total-return
#: methodology note says "dividends reinvested", and the scenario caveat
#: mentions "changing correlations"; none of those are removed content.
REMOVED_TOKENS = (
    "P/E", "ROE", "ROA", "EV/EBITDA", "RSI", "MACD", "Momentum",
    "weighted harmonic", "Payout", "payout", "Indicated dividend",
    "indicated dividend", "distribution yield", "Dividend Analysis",
    "Composite", "percentile", "Insider", "Institutional", "DuPont",
    "β vs fund", "correlation heatmap", "Technical", "net insider",
)


def _prices(n=300, start=100.0, step=0.4, seed_offset=0.0) -> pd.Series:
    index = pd.bdate_range(end="2026-07-17", periods=n)
    values = [start + i * step + ((i + seed_offset) % 7) for i in range(n)]
    return pd.Series(values, index=index)


def _bundle(**overrides):
    rows_ext = [
        {"symbol": "AAA", "name": "Alpha Corp", "weight": 0.30, "price": 100.0,
         "target": 120.0, "upside": 0.20, "n_analysts": 20, "flags": [],
         "sector": "Technology", "target_low": 90.0, "target_high": 150.0,
         "target_stat": "median", "dispersion": 0.5},
        {"symbol": "BBB", "name": "Beta Inc", "weight": 0.20, "price": 50.0,
         "target": 55.0, "upside": 0.10, "n_analysts": 2, "flags": ["few-analysts"],
         "sector": "Technology", "target_low": None, "target_high": None,
         "target_stat": "mean", "dispersion": None},
    ]
    bundle = {
        "fund": "TEST",
        "generated_at": "2026-07-21 12:00",
        "analysis": {
            "fund": "TEST", "rows_ext": rows_ext,
            "rows": [(r["symbol"], r["weight"], r["price"], r["target"], r["upside"]) for r in rows_ext],
            "blended_upside": 0.16, "coverage": 0.50, "top_n_weight": 0.50,
            "unanalyzed_tail": 0.50, "effective_n": 1.9, "hhi": 0.13,
            "holdings_source": "issuer file (test)", "holdings_as_of": "2026-07-17",
            "warnings": [], "target_stats_used": ["median", "mean"],
        },
        "fund_meta": {"name": "Test Fund", "category": "Large Blend",
                      "sector_weights": {"technology": 0.8, "energy": 0.2}},
        "benchmarks": [Benchmark("SPY", "broad US large-cap reference", "broad")],
        "history": {
            "TEST": {"total_return": _prices(), "price": _prices(), "as_of": "2026-07-17",
                     "currency": "USD"},
            "SPY": {"total_return": _prices(step=0.25, seed_offset=2), "as_of": "2026-07-17"},
        },
        "benchmark_meta": {"SPY": {"sector_weights": {"technology": 0.35, "energy": 0.05}}},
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
    def test_surviving_blocks_present(self, computed):
        for key in ("returns", "regressions", "risk", "scenarios", "conclusion", "charts"):
            assert key in computed, key

    def test_removed_blocks_absent(self, computed):
        for key in ("fundamentals_rows", "dividend_rows", "weighted", "weighted_yield",
                    "holding_betas", "correlation", "holding_technicals", "fund_technicals",
                    "signals", "benchmark_fundamentals"):
            assert key not in computed, key

    def test_beta_and_r2_computed(self, computed):
        regression = computed["regressions"]["SPY"]
        assert regression.beta is not None and regression.r_squared is not None

    def test_scenario_table_is_beta_times_grid(self, computed):
        beta = computed["regressions"]["SPY"].beta
        for row in computed["scenarios"]["SPY"]:
            assert row["fund_move"] == pytest.approx(beta * row["index_move"])

    def test_seven_charts_render(self, computed):
        assert set(computed["charts"]) == {
            "performance", "excess", "drawdown", "beta", "scenarios", "upside", "sectors"
        }
        for name, encoded in computed["charts"].items():
            assert isinstance(encoded, str) and len(encoded) > 100, name

    def test_missing_data_yields_placeholder_not_crash(self):
        bundle = _bundle()
        bundle["history"] = {}
        data = builder.compute_report(bundle)
        assert data["charts"]["performance"]  # placeholder, not an exception
        assert data["regressions"] == {}

    def test_conclusion_metrics_are_surviving_only(self, computed):
        metrics = computed["conclusion_metrics"]
        assert "fund_pe" not in metrics and "fund_roe" not in metrics
        assert "dividend_yield" not in metrics and "insider_buying_count" not in metrics
        assert "tracking_error" in metrics  # newly surfaced in the risk sentence


class TestRenderHtml:
    def test_self_contained_no_external_requests(self, rendered):
        assert not re.search(r"https?://", rendered)
        assert re.findall(r'(?:src|href)="(?!data:|#)([^"]+)"', rendered) == []

    def test_seven_charts_base64_embedded(self, rendered):
        assert rendered.count("src=\"data:image/png;base64,") == 7

    def test_only_surviving_sections(self, rendered):
        assert builder.SECTIONS == ("dashboard", "performance", "risk", "holdings",
                                    "conclusion", "glossary", "sources")
        for section in builder.SECTIONS:
            assert f"id='{section}'" in rendered and f'href="#{section}"' in rendered
        for gone in ("id='fundamentals'", "id='dividends'", "id='technicals'", "id='signals'"):
            assert gone not in rendered

    def test_removed_content_absent_everywhere(self, rendered):
        # §9.1: none of the removed families appear in table/section/dashboard/
        # chart-alt/conclusion/sources. Scan the VISIBLE text only: base64 PNG
        # blobs contain arbitrary byte sequences (a random "P/E"/"ROA" inside
        # image data is not report content), and the mandated disclaimer
        # legitimately says "indicated dividends".
        from fund_analyzer.report.templates import DISCLAIMER

        visible = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", rendered)
        visible = visible.replace(DISCLAIMER, "")
        for token in REMOVED_TOKENS:
            assert token not in visible, f"removed token leaked: {token!r}"

    def test_holdings_table_is_identity_realized_and_upside(self, rendered):
        holdings = rendered.split("id='holdings'")[1].split("id='conclusion'")[0]
        assert ">Identity<" in holdings and ">Analyst upside (forward)<" in holdings
        assert ">Realized<" in holdings                       # v7 contribution group
        assert ">Symbol<" in holdings and ">Target source<" in holdings
        assert ">Dispersion (low–high)<" in holdings
        assert ">Contribution (" in holdings                  # v7 contribution column
        # No valuation/quality/sensitivity/technical/signal headers.
        for gone in (">Fwd P/E<", ">ROE<", ">ROA<", ">RSI<", ">β vs", ">Pctile<"):
            assert gone not in holdings

    def test_holdings_na_safe(self, rendered):
        # BBB has no low/high targets → dispersion cell renders n/a, not a crash.
        holdings = rendered.split("id='holdings'")[1].split("id='conclusion'")[0]
        assert "n/a" in holdings

    def test_fund_vs_benchmark_intact(self, rendered):
        assert "broad US large-cap reference" in rendered  # benchmark + rationale
        assert "total-return" in rendered
        assert "Beta" in rendered and "R²" in rendered
        assert "Index sensitivity" in rendered
        assert "linear approximation" in rendered
        assert "Sharpe" in rendered and "VaR" in rendered
        assert "Sector allocation" in rendered

    def test_risk_free_stated(self, rendered):
        assert "Risk-free rate used: 4.00%" in rendered

    def test_disclaimer_and_print_css(self, rendered):
        from fund_analyzer.report.templates import DISCLAIMER

        assert DISCLAIMER.split(".")[0] in rendered
        assert "@media print" in rendered
        assert "display: table-header-group" in rendered
        assert "break-inside: avoid" in rendered

    def test_section_toggle_still_supported(self, computed):
        partial = builder.render_html(computed, sections=["dashboard", "conclusion"])
        assert "id='dashboard'" in partial
        assert "id='holdings'" not in partial and "id='risk'" not in partial

    def test_provenance_reduced_but_honest(self, rendered):
        sources = rendered.split("id='sources'")[1]
        assert "Beta / alpha / R²" in sources
        assert "Risk suite" in sources
        assert "Refinitiv/LSEG" in sources  # honest analyst-target attribution
        # removed provenance rows:
        assert "Dividends" not in sources and "Fundamentals" not in sources
        assert "13F" not in sources and "Insider" not in sources

    def test_determinism_modulo_timestamp(self, computed):
        first = builder.render_html(computed)
        second = builder.render_html(builder.compute_report(_bundle()))
        strip = lambda t: t.replace("2026-07-21 12:00", "T")  # noqa: E731
        assert strip(first) == strip(second)


class TestNarrative:
    def test_conclusion_has_no_banned_phrase(self, computed):
        assert check_compliance(render_conclusion_text(computed["conclusion"])) == []

    def test_every_sentence_traces_to_surviving_metric(self, computed):
        metrics = computed["conclusion_metrics"]
        emitted = {s.metric for s in computed["conclusion"]}
        assert emitted <= set(metrics)
        for sentence in computed["conclusion"]:
            assert metrics[sentence.metric] is not None
        # None of the removed metric families produce a sentence.
        assert emitted.isdisjoint({"fund_pe", "fund_roe", "dividend_yield", "signals"})

    def test_risk_sentence_includes_tracking_error(self):
        sentences = build_conclusion({
            "fund": "X", "window": "1Y", "primary_benchmark": "SPY",
            "volatility": 0.24, "max_drawdown": -0.33, "tracking_error": 0.06,
        })
        text = " ".join(s.text for s in sentences)
        assert "tracking error" in text and "6.0%" in text

    def test_banned_phrases_detected(self):
        assert "buy" in check_compliance("You should buy this fund")
        assert check_compliance("The fund returned 12% versus 10%.") == []

    def test_advisory_sentence_never_emitted(self):
        for sentence in build_conclusion({"fund": "buy this now", "window": "1Y",
                                          "fund_return": 0.10}):
            assert check_compliance(sentence.text) == []

    def test_missing_metrics_skip_sentences(self):
        assert build_conclusion({"fund": "X", "window": "1Y"}) == []

    def test_performance_sentence_has_past_performance_note(self):
        sentences = build_conclusion({
            "fund": "X", "window": "1Y", "fund_return": 0.10,
            "benchmark_return": 0.08, "active_return": 0.02, "primary_benchmark": "SPY",
        })
        assert "Past performance does not indicate future results" in sentences[0].text

    def test_banned_list_covers_core_verbs(self):
        for verb in ("buy", "sell", "hold", "should", "recommend"):
            assert verb in BANNED_PHRASES


class TestChartsAndCost:
    def test_only_seven_chart_functions_exist(self):
        assert not hasattr(charts, "chart_correlation")
        assert not hasattr(charts, "chart_fundamentals")
        for name in ("chart_rebased_performance", "chart_excess_return", "chart_drawdown",
                     "chart_beta_scatter", "chart_scenarios", "chart_holding_upside",
                     "chart_sector_allocation"):
            assert hasattr(charts, name)

    def test_placeholder_is_valid_png(self):
        import base64

        assert base64.b64decode(charts.placeholder("T", "no data", dpi=50))[:4] == b"\x89PNG"

    def test_chart_bytes_deterministic(self):
        charts.reset_palette()
        one = charts.chart_scenarios("F", "B", [{"index_move": 0.1, "fund_move": 0.13}], 1.3, dpi=50)
        charts.reset_palette()
        two = charts.chart_scenarios("F", "B", [{"index_move": 0.1, "fund_move": 0.13}], 1.3, dpi=50)
        assert one == two

    def test_cost_estimator_reduced_formula(self):
        # v4.1: n_holdings + n_benchmarks*2 + 2 (no per-holding market data).
        assert estimate_report_calls(10, 2) == 10 + 2 * 2 + 2


def test_analytics_no_longer_exposes_removed_functions():
    from fund_analyzer import analytics as an

    for gone in ("weighted_harmonic", "weighted_mean", "correlation_matrix",
                 "technicals", "rsi", "sma", "macd", "momentum_12_1", "dupont",
                 "expected_income_per_10k"):
        assert not hasattr(an, gone), gone


def test_marketdata_no_longer_exposes_removed_methods():
    from fund_analyzer.providers.marketdata import MarketDataProvider

    provider = MarketDataProvider()
    assert not hasattr(provider, "get_dividends")
    assert not hasattr(provider, "get_fundamentals")
    assert hasattr(provider, "get_price_history") and hasattr(provider, "get_fund_meta")


def test_banned_list_covers_retail_hype_words():
    """Audit F-11: the verdict vocabulary the original list missed. 'conviction'
    is intentionally NOT banned (neutral signal-strength term used app-wide)."""
    from fund_analyzer.report.narrative import check_compliance
    for w in ("compelling", "must own", "no-brainer", "back up the truck",
              "slam dunk", "screaming", "table pounder"):
        assert check_compliance(f"a {w} pick"), f"{w!r} should be banned"
    assert check_compliance("this is a low-conviction target") == []  # stays clean
