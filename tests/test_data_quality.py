"""Tests for the data-quality confidence line — facts, degradation, wiring."""

from __future__ import annotations

from fund_analyzer import data_quality as dq
from fund_analyzer.report.narrative import check_compliance

FULL = {"rows_ext": [1] * 10, "total_holdings_count": 2900, "coverage": 0.49,
        "holdings_full": False, "holdings_as_of": "2026-07-17", "holdings_source": "issuer file"}
RES_OK = {"primary": "IWF", "flags": [], "candidates": [{"symbol": "IWF", "r_squared": 0.91}]}
META_OK = {"category": "Large Growth"}


def test_full_line_has_all_four_facts():
    d = dq.assess(FULL, resolution=RES_OK, meta=META_OK)
    keys = [f.key for f in d.facts]
    assert keys == ["basis", "category", "benchmark", "staleness"]
    assert "10 of ~2900 holdings" in d.line and "49% of fund weight" in d.line
    assert "Large Growth" in d.line and "IWF validated (R²=0.91)" in d.line
    assert "as of 2026-07-17" in d.line
    # 49% top-10 coverage is honestly a limited basis → basis flagged, rest ok
    oks = {f.key: f.ok for f in d.facts}
    assert oks == {"basis": False, "category": True, "benchmark": True, "staleness": True}
    assert d.all_ok is False


def test_all_ok_when_coverage_and_benchmark_solid():
    solid = {**FULL, "coverage": 0.85}
    d = dq.assess(solid, resolution=RES_OK, meta=META_OK)
    assert d.all_ok is True


def test_tab_line_is_basis_and_freshness_only():
    d = dq.assess(FULL)                       # no resolution/meta
    assert [f.key for f in d.facts] == ["basis", "staleness"]
    assert "IWF" not in d.line and "Large Growth" not in d.line


def test_degradation_flags_each_missing_fact():
    a = {"rows_ext": [1] * 10, "total_holdings_count": None, "coverage": 0.30,
         "holdings_full": False, "holdings_as_of": None}
    d = dq.assess(a, resolution={"primary": "VTI", "flags": ["UNRESOLVED"], "candidates": []},
                  meta={"category": None})
    oks = {f.key: f.ok for f in d.facts}
    assert oks == {"basis": False, "category": False, "benchmark": False, "staleness": False}
    assert d.all_ok is False
    assert "unresolved" in d.line and "unavailable" in d.line and "as-of date unavailable" in d.line


def test_full_holdings_reads_as_all_names():
    a = {"rows_ext": [1] * 500, "total_holdings_count": 503, "coverage": 0.98,
         "holdings_full": True, "holdings_as_of": "2026-07-18", "holdings_source": "issuer"}
    d = dq.assess(a, resolution=RES_OK, meta=META_OK)
    assert "all 503 holdings" in d.line and "98% of fund weight analyzed" in d.line
    assert next(f for f in d.facts if f.key == "basis").ok is True


def test_benchmark_flag_variants():
    def bench_value(flags, cands=()):
        d = dq.assess(FULL, resolution={"primary": "X", "flags": list(flags), "candidates": list(cands)})
        return next(f for f in d.facts if f.key == "benchmark")
    assert not bench_value(["UNVALIDATED"]).ok and "not empirically validated" in bench_value(["UNVALIDATED"]).value
    assert not bench_value(["METADATA_CONFLICT"]).ok
    sw = bench_value(["AUTO_SWITCH"], [{"symbol": "X", "r_squared": 0.8}])
    assert sw.ok and "empirically switched" in sw.value and "R²=0.80" in sw.value


def test_all_lines_banned_phrase_clean():
    cases = [dq.assess(FULL, resolution=RES_OK, meta=META_OK), dq.assess(FULL),
             dq.assess({"rows_ext": [], "coverage": None}, resolution={"primary": "VTI",
                       "flags": ["UNRESOLVED"], "candidates": []}, meta={"category": None})]
    for d in cases:
        assert check_compliance(d.line) == []


def test_report_to_result_includes_data_quality():
    """The analyze result carries the basis+freshness line for the GUI."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("trb", "tests/test_report_builder.py")
    trb = importlib.util.module_from_spec(spec); spec.loader.exec_module(trb)
    from fund_analyzer.report import builder
    data = builder.compute_report(trb._bundle())
    assert data["data_quality"]["line"].startswith("Based on ")
    html = builder.render_html(data)
    assert "class='dataquality'" in html            # rendered in the dashboard
