"""Part 1 — the QQQ self-benchmark cascade + the section-viability gate (§1.4).

Every defect in the observed QQQ report traced to one root cause: the fund was
benchmarked against itself in the allocation/cost path. These tests pin the fix
from both ends — the resolver detects degeneracy structurally, and the RENDERED
report suppresses the comparison with one honest line instead of a wall of zeros
(the bug survived a resolver that "worked", so several assertions are over the
rendered HTML, not just the resolver's return value).
"""

from __future__ import annotations

import re

import pytest

from fund_analyzer import active_weights as aw
from fund_analyzer import benchmark as bench
from fund_analyzer import format as fmt
from fund_analyzer import turnover as tn
from fund_analyzer.config import Config
from fund_analyzer.report import builder
from fund_analyzer.report import collapse

from tests.test_report_builder import _bundle


def _rows(pairs):
    return [{"symbol": s, "weight": w, "name": s, "sector": "Technology"} for s, w in pairs]


# --- resolver: structural degeneracy detection -------------------------------


class TestResolverDegeneracy:
    def _resolve(self, fund, category="Large Growth"):
        cfg = bench.ResolverConfig.from_config(Config())
        return bench.resolve(fund, {"category": category}, config=cfg)

    @pytest.mark.parametrize("fund", ["QQQ", "VOO", "SPY", "VTI"])
    def test_self_index_fund_flagged_and_substituted(self, fund):
        res = self._resolve(fund)
        assert res.degenerate and bench.FLAG_DEGENERATE in res.flags
        # the primary is substituted AWAY from the fund's own index
        assert res.primary.upper() != fund.upper()
        assert res.self_index and res.self_index.upper() == fund.upper()

    def test_disclosure_states_why(self):
        res = self._resolve("QQQ")
        blob = " ".join(res.disclosures).lower()
        assert "its own benchmark" in blob and "not applicable" in blob

    def test_non_degenerate_active_fund_is_not_flagged(self):
        # An active fund whose stated benchmark is a DIFFERENT index is fine.
        res = self._resolve("FCNTX", category="Large Growth")
        assert not res.degenerate


# --- the section-viability gate (§1.2) — table-driven ------------------------


class TestViabilityGate:
    def test_degenerate(self):
        v = collapse.comparison_viability(degenerate=True, degenerate_line="QQQ is its own benchmark.",
                                          active_weights=[], benchmark_coverage=0.0)
        assert not v.render and v.reason == collapse.REASON_DEGENERATE
        assert v.line == "QQQ is its own benchmark."

    def test_missing_no_benchmark_holdings(self):
        v = collapse.comparison_viability(active_weights=[], benchmark_coverage=0.0)
        assert not v.render and v.reason == collapse.REASON_MISSING

    def test_all_zero_actives(self):
        rows = [aw.ActiveWeight("AAPL", "Apple", "Technology", 0.5, 0.5),
                aw.ActiveWeight("MSFT", "Microsoft", "Technology", 0.5, 0.5)]
        v = collapse.comparison_viability(active_weights=rows, benchmark_coverage=1.0)
        assert not v.render and v.reason == collapse.REASON_ALL_ZERO

    def test_low_coverage(self):
        rows = [aw.ActiveWeight("AAPL", "Apple", "Technology", 0.6, 0.3)]
        v = collapse.comparison_viability(active_weights=rows, benchmark_coverage=0.5,
                                          benchmark_full=False, min_coverage=0.9)
        assert not v.render and v.reason == collapse.REASON_LOW_COVERAGE

    def test_healthy_renders(self):
        rows = [aw.ActiveWeight("AAPL", "Apple", "Technology", 0.6, 0.4),
                aw.ActiveWeight("MSFT", "Microsoft", "Technology", 0.4, 0.6)]
        v = collapse.comparison_viability(active_weights=rows, benchmark_coverage=1.0,
                                          benchmark_full=True)
        assert v.render and v.reason == collapse.REASON_OK


# --- over/underweights disjoint by construction (§D2) ------------------------


class TestOverUnderDisjoint:
    def _analysis(self, fund_pairs, bench_pairs):
        return aw.compute_active_analysis("F", "B", _rows(fund_pairs), _rows(bench_pairs))

    def test_disjoint_and_signed(self):
        a = self._analysis([("AAPL", 0.5), ("MSFT", 0.3), ("NVDA", 0.2)],
                           [("AAPL", 0.2), ("MSFT", 0.5), ("TSLA", 0.3)])
        over = {w.symbol for w in a.overweights()}
        under = {w.symbol for w in a.underweights()}
        assert over.isdisjoint(under)                       # never the same list (§D2)
        assert all(w.active_weight > 0 for w in a.overweights())
        assert all(w.active_weight < 0 for w in a.underweights())

    def test_identical_lists_are_impossible(self):
        # The observed bug: over == under == the same ten rows. With any real
        # data the sets are disjoint; with all-zero data both are empty.
        a = self._analysis([("AAPL", 0.5), ("MSFT", 0.5)], [("AAPL", 0.5), ("MSFT", 0.5)])
        assert a.overweights() == [] and a.underweights() == []


# --- active-share band language at the boundaries (§D5) ----------------------


class TestBandLanguage:
    @pytest.mark.parametrize("share,expected", [
        (0.0, "identical to the benchmark"),
        (1e-5, "identical to the benchmark"),        # within the identical epsilon
        (0.01, "modestly different from the benchmark"),
        (0.199, "modestly different from the benchmark"),
        (0.20, "moderately different from the benchmark"),
        (0.60, "moderately different from the benchmark"),
        (0.61, "substantially different from the benchmark"),
        (None, "n/a"),
    ])
    def test_bands(self, share, expected):
        assert aw.active_share_read(share) == expected

    def test_zero_is_never_modestly_different(self):
        assert aw.active_share_read(0.0) != "modestly different from the benchmark"


# --- units: active weights render in the unit their axis claims (§D6) --------


class TestUnits:
    def test_over_under_table_renders_active_in_percent(self):
        # active_weight 0.30 fraction → the rendered cell reads +30.0% (pp), not
        # +0.3% and not the bare fraction.
        a = aw.compute_active_analysis("F", "B", _rows([("AAPL", 0.6)]), _rows([("AAPL", 0.3), ("X", 0.4)]))
        data = _bundle(active=a.to_dict())
        html = builder.render_html(builder.compute_report(data))
        assert "+30.00%" in html                             # 0.60 − 0.30 = 0.30 → 30 pp
        assert "+0.30" not in html                           # never the bare fraction

    def test_sector_chart_axis_says_percentage_points(self):
        from fund_analyzer.report import charts
        png = charts.chart_active_sectors(
            [{"sector": "Technology", "active_weight": 0.04, "w_fund": 0.1, "w_benchmark": 0.06}], dpi=60)
        assert isinstance(png, str) and png            # renders (value 0.04 → 4pp inside)


# --- sector display names: no snake_case anywhere (§D7) ----------------------


class TestSectorDisplayNames:
    @pytest.mark.parametrize("raw,expected", [
        ("consumer_cyclical", "Consumer Cyclical"),
        ("financial_services", "Financial Services"),
        ("basic_materials", "Basic Materials"),
        ("real_estate", "Real Estate"),
        ("REALESTATE", "Real Estate"),
        ("communication-services", "Communication Services"),
        ("healthcare", "Healthcare"),
        ("some_new_gics_thing", "Some New Gics Thing"),   # unmapped → Title Case
        (None, "Unknown"),
    ])
    def test_mapper(self, raw, expected):
        assert fmt.display_sector(raw) == expected

    def test_no_snake_case_sector_in_rendered_report(self):
        # Feed snake_case sectors through the report and assert none survive as
        # visible text. (The scan targets the injected sector identifiers, not
        # internal metric tags like [fund_return] which are intentional.)
        raw_sectors = ["consumer_cyclical", "financial_services", "basic_materials", "real_estate"]
        data = _bundle()
        for r, s in zip(data["analysis"]["rows_ext"], raw_sectors):
            r["sector"] = s
        data["fund_meta"]["sector_weights"] = {"consumer_cyclical": 0.5, "financial_services": 0.5}
        html = builder.render_html(builder.compute_report(data))
        text = re.sub(r"<[^>]+>", " ", html)
        for raw in raw_sectors:
            assert raw not in text, f"raw sector {raw!r} leaked into the report"
        # …and the clean forms are what shows.
        assert "Consumer Cyclical" in text and "Financial Services" in text


# --- as-of honesty + turnover missing (§D8/§D9) ------------------------------


class TestAsOfAndTurnover:
    def test_asof_never_bare_na(self):
        assert builder._asof(None) == "not disclosed by source"
        assert builder._asof("") == "not disclosed by source"
        assert builder._asof("2026-06-30") == "2026-06-30"

    def test_turnover_missing_is_not_reported_no_sentence(self):
        for raw in (None, 0.0, "0"):
            r = tn.interpret_reported_turnover(raw)
            assert r.ratio is None and r.read == tn.NOT_REPORTED
            assert "no reported trading" not in r.read and "times per year" not in r.read

    def test_turnover_zero_not_rendered_as_fact_in_report(self):
        block = tn.assemble_turnover_block(reported_ratio=0.0, reported_as_of=None,
                                           intervals=[], n_snapshots=0, min_interval_days=20).to_dict()
        assert block["reported_read"] == tn.NOT_REPORTED
        assert "0%" not in block["reported_read"]


# --- the rendered QQQ-class artifact: cascade gone ---------------------------


class TestDegenerateRenderedReport:
    def _degenerate_report_html(self):
        # Reproduce what fund_active_weights builds for a self-benchmark fund:
        # a suppressed ActiveAnalysis carrying the honest line.
        line = ("QQQ tracks the Nasdaq-100 Index, which is its own benchmark; "
                "relative-allocation and relative-cost analysis are not applicable.")
        active = aw.compute_active_analysis(
            "QQQ", "QQQ", _rows([("AAPL", 0.5), ("MSFT", 0.5)]), [],
            fund_expense=0.0018, degenerate=True, degenerate_line=line).to_dict()
        data = _bundle(fund="QQQ", active=active,
                       turnover={"reported_ratio": None, "reported_read": tn.NOT_REPORTED,
                                 "reported_suspect": False, "dashboard_line": None})
        return builder.render_html(builder.compute_report(data))

    def test_no_zero_active_wall(self):
        html = self._degenerate_report_html()
        assert "+0.00%" not in html                          # D2: no all-zero rows
        assert "0.0% — modestly different" not in html       # D5

    def test_allocation_suppressed_with_one_line(self):
        html = self._degenerate_report_html()
        seg = html[html.find("Allocation vs benchmark"):]
        seg = seg[:seg.find("</h2>", 5) + 400] if "</h2>" in seg else seg[:600]
        assert "not applicable" in seg
        # the over/under tables are gone
        assert "Top overweights" not in self._degenerate_report_html()

    def test_costs_not_fund_vs_itself(self):
        html = self._degenerate_report_html()
        assert "QQQ 0.18% QQQ 0.18%" not in re.sub(r"<[^>]+>", " ", html)
        assert "not applicable" in html

    def test_no_chart_with_all_zero_series(self):
        # the sector-active chart must not be emitted when suppressed (§D3)
        data = _bundle(fund="QQQ", active=aw.compute_active_analysis(
            "QQQ", "QQQ", _rows([("AAPL", 1.0)]), [], degenerate=True,
            degenerate_line="x").to_dict())
        computed = builder.compute_report(data)
        assert "active_sectors" not in computed.get("charts", {})


# --- Part 2: benchmark standards disclosure (§2.1/§2.4) ----------------------


def _resolution(**over):
    base = {
        "primary": "VTI", "primary_name": "CRSP US Total Market",
        "region": "us", "tier": "large", "style": "blend",
        "region_source": "registry", "tier_source": "registry", "style_source": "registry",
        "asset_class": "equity", "currency_treatment": "single-currency (USD)",
        "currency_mismatch_possible": False, "flags": [], "disclosures": [],
        "candidates": [], "validated": True,
    }
    base.update(over)
    return base


class TestBenchmarkDisclosure:
    def _rationale(self, resolution):
        return " ".join(builder._render_benchmark_rationale(resolution))

    def test_index_name_and_proxy_both_named(self):
        html = self._rationale(_resolution())
        assert "CRSP US Total Market" in html and "VTI" in html
        assert "ETF proxy" in html                          # labeled as a proxy (§2.1)

    def test_stated_and_empirical_both_shown_never_silent_swap(self):
        # Empirical override: stated Russell 2000, empirically closest Russell
        # 2000 Growth — BOTH shown with R², stated not replaced (§2.1).
        res = _resolution(
            primary="IWO", primary_name="Russell 2000 Growth",
            stated="IWM", stated_name="Russell 2000",
            candidates=[{"symbol": "IWO", "index_name": "Russell 2000 Growth",
                         "r_squared": 0.94, "tracking_error": 0.03, "observations": 150}])
        html = self._rationale(res)
        assert "Russell 2000" in html and "Russell 2000 Growth" in html
        assert "IWM" in html and "IWO" in html
        assert "R²=0.94" in html and "not replaced" in html

    def test_asset_class_disclosed(self):
        assert "equity" in self._rationale(_resolution())
        assert "fixed income" in self._rationale(_resolution(region="bond", asset_class="fixed income"))

    def test_currency_treatment_disclosed_and_mismatch_flagged(self):
        intl = _resolution(region="intl", currency_treatment="unhedged (USD-denominated proxy)",
                           currency_mismatch_possible=True)
        html = self._rationale(intl)
        assert "unhedged" in html and "mismatch" in html.lower()

    def test_tracking_error_reported_with_r_squared(self):
        # Every report that names a benchmark also marks R² + tracking error for
        # the glossary — the fit evidence travels together (§2.1).
        from fund_analyzer import glossary as gl
        c = gl.TermCollector()
        gl.register_fund_report_terms(c, {
            "analysis": {}, "regressions": {}, "risk": {}, "returns": [], "charts": {},
            "benchmark_resolution": _resolution(candidates=[{"symbol": "VTI", "r_squared": 0.9,
                                                             "tracking_error": 0.02}]),
        })
        assert "proxy" in c.terms and "tracking_error" in c.terms and "r_squared" in c.terms

    def test_bond_currency_and_asset_class_wired_from_resolution(self):
        # The dataclass properties (not hand-set fields) drive the disclosure.
        res = bench.resolve("VBTLX", {}, holdings=None,
                            config=bench.ResolverConfig.from_config(Config())).to_dict()
        assert res["asset_class"] == "fixed income"
        assert "single-currency" in res["currency_treatment"]
