"""Benchmark resolver tests — offline, deterministic (synthetic returns).

Covers the four-layer resolver (registry → category → holdings → empirical
validation): the named ARTSX/WCM regressions, the researched matrix cells, the
loud UNRESOLVED/UNSUPPORTED/PROXY_GAP flags, precedence (manual > registry >
category > holdings), key normalization, determinism, trace completeness, and
the Layer-3 validator's validate / auto-switch / conflict / margin-boundary /
insufficient-history behaviors with hand-built return series.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import benchmark as bench
from fund_analyzer.benchmark import (
    ResolverConfig,
    build_candidate_pool,
    load_matrix,
    load_registry,
    parse_category,
    resolve,
)

SPY_LIKE = {"SPY", "IVV", "VOO", "IVE", "IVW"}  # things a small/intl fund must never get


def cfg(**over):
    base = dict(matrix=load_matrix(), registry=load_registry())
    base.update(over)
    return ResolverConfig(**base)


def _holdings(*pairs, symbol="AAA"):
    """(cap, weight) → holding rows with US-plain symbols unless overridden."""
    return [{"symbol": f"{symbol}{i}", "market_cap": c, "weight": w, "flags": []}
            for i, (c, w) in enumerate(pairs)]


def _foreign_holdings(*pairs):
    return [{"symbol": f"X{i}.L", "market_cap": c, "weight": w, "flags": []}
            for i, (c, w) in enumerate(pairs)]


# --- synthetic returns (Layer 3) ---------------------------------------------

WEEKS = pd.date_range("2021-01-01", periods=160, freq="W")


def _streams(symbols, seed=0):
    rng = np.random.RandomState(seed)
    return {s: pd.Series(rng.normal(0.001, 0.02, len(WEEKS)), index=WEEKS) for s in symbols}


def _fetcher(fund_series, streams, fund="FUND"):
    store = dict(streams)
    store[fund.upper()] = fund_series

    def fetch(symbol):
        return store.get(symbol.upper())

    return fetch


def _track(streams, target, weight=0.95, seed=1):
    rng = np.random.RandomState(seed)
    noise = pd.Series(rng.normal(0, 0.02, len(WEEKS)), index=WEEKS)
    return weight * streams[target] + (1 - weight) * noise


# ============================================================================
#  Category parsing (region FIRST, then size/style) — §2
# ============================================================================


class TestParseCategory:
    @pytest.mark.parametrize("text,region,tier,style", [
        ("Large Value", "us", "large", "value"),
        ("Large Blend", "us", "large", "blend"),
        ("Large Growth", "us", "large", "growth"),
        ("Mid-Cap Value", "us", "mid", "value"),
        ("Mid-Cap Blend", "us", "mid", "blend"),
        ("Mid-Cap Growth", "us", "mid", "growth"),
        ("Small Value", "us", "small", "value"),
        ("Small Blend", "us", "small", "blend"),
        ("Small Growth", "us", "small", "growth"),
        ("small-cap  growth", "us", "small", "growth"),   # spacing/case
        ("SMID Blend", "us", "smid", "blend"),
        ("Small/Mid Growth", "us", "smid", "growth"),
        ("Foreign Large Growth", "intl", "large", "growth"),
        ("Foreign Large Blend", "intl", "large", "blend"),
        ("Foreign Large Value", "intl", "large", "value"),
        ("Foreign Small/Mid Growth", "intl", "smid", "growth"),
        ("Diversified Emerging Mkts", "intl", None, None),
        ("World Large-Stock Blend", "global", "large", "blend"),
        ("Global Large-Cap", "global", "large", None),
        ("Europe Stock", "intl", None, None),
        ("Japan Stock", "intl", None, None),
    ])
    def test_region_tier_style(self, text, region, tier, style):
        p = parse_category(text)
        assert p["region"] == region, p
        assert p["tier"] == tier, p
        assert p["style"] == style, p

    def test_sector_names(self):
        assert parse_category("Technology")["sector"] == "technology"
        assert parse_category("Health")["sector"] == "healthcare"
        assert parse_category("Real Estate")["sector"] == "real_estate"

    def test_equal_weight(self):
        assert parse_category("Large Blend Equal Weight")["equal_weight"] is True

    def test_smid_not_swallowed_by_small(self):
        assert parse_category("Small/Mid Blend")["tier"] == "smid"

    def test_empty(self):
        p = parse_category(None)
        assert p["region"] is None and p["tier"] is None and p["style"] is None


# ============================================================================
#  Named regressions — the whole point (§6, §7.1–7.2)
# ============================================================================


class TestNamedRegressions:
    def test_artsx_registry_iwo_primary_iwm_stated_never_spy(self):
        r = resolve("ARTSX", {"category": "Small Growth"}, config=cfg())
        assert r.primary == "IWO"          # Russell 2000 Growth (like-for-like)
        assert r.stated == "IWM"           # Russell 2000 (stated)
        assert r.region == "us" and r.tier == "small" and r.style == "growth"
        symbols = {b.symbol for b in r.benchmarks()}
        assert symbols.isdisjoint(SPY_LIKE)      # never SPY / S&P proxies
        assert "IJH" not in symbols and "IJT" not in symbols  # never S&P family

    @pytest.mark.parametrize("fund", ["WCMRX", "WCMIX"])
    def test_wcm_registry_acwx_region_intl_us_matrix_untouched(self, fund):
        r = resolve(fund, {"category": "Foreign Large Growth"}, config=cfg())
        assert r.primary == "ACWX"
        assert r.region == "intl"
        # US size×style matrix must NOT have been consulted: the matrix trace
        # verdict is an intl cell, and no us tier drove the choice.
        matrix_layers = [t for t in r.trace if t.layer == "matrix"]
        assert matrix_layers and matrix_layers[0].input.startswith("intl/")
        assert r.tier_source.startswith("registry")

    def test_non_registry_foreign_large_growth_still_acwx_not_efa(self):
        # A fund NOT in the registry, only a category → region=intl → ACWX,
        # never EFA (the old crude-substring bug) and never a US cell.
        r = resolve("FOOBR", {"category": "Foreign Large Growth"}, config=cfg())
        assert r.primary == "ACWX" and r.region == "intl"
        assert r.primary not in SPY_LIKE

    def test_non_registry_small_growth_uses_russell_not_sp(self):
        r = resolve("PRDSX", {"category": "Small Growth"}, config=cfg())
        assert r.primary == "IWO"  # Russell 2000 Growth, not IJT (S&P 600)


# ============================================================================
#  Region resolved BEFORE size/style (R2)
# ============================================================================


class TestRegionBeforeSizeStyle:
    def test_intl_category_never_hits_us_tier_cell(self):
        r = resolve("XINTL", {"category": "Foreign Large Value"}, config=cfg())
        assert r.region == "intl"
        matrix_layer = next(t for t in r.trace if t.layer == "matrix")
        assert matrix_layer.input.startswith("intl/")

    def test_holdings_region_intl_from_foreign_listings(self):
        # No category; mostly foreign-listed holdings → region intl (not us).
        r = resolve("HLDG", {}, holdings=_foreign_holdings((5e9, 0.6), (8e9, 0.4)), config=cfg())
        assert r.region == "intl"

    def test_emerging_markets_category(self):
        r = resolve("EMFND", {"category": "Diversified Emerging Mkts"}, config=cfg())
        assert r.primary == "IEMG" and r.region == "intl"


# ============================================================================
#  Matrix cells — the researched table (§2)
# ============================================================================


class TestMatrixCells:
    @pytest.mark.parametrize("category,expected", [
        ("Large Value", "IWD"), ("Large Blend", "SPY"), ("Large Growth", "IWF"),
        ("Mid-Cap Value", "IWS"), ("Mid-Cap Blend", "IWR"), ("Mid-Cap Growth", "IWP"),
        ("Small Value", "IWN"), ("Small Blend", "IWM"), ("Small Growth", "IWO"),
    ])
    def test_us_nine_box_russell_default(self, category, expected):
        r = resolve("USFND", {"category": category}, config=cfg())
        assert r.primary == expected

    @pytest.mark.parametrize("category,expected", [
        ("Small Growth", "IJT"), ("Large Value", "IVE"), ("Mid-Cap Blend", "IJH"),
    ])
    def test_sp_family_override(self, category, expected):
        r = resolve("USFND", {"category": category}, config=cfg(family="sp"))
        assert r.primary == expected

    def test_smid_maps_to_vxf_with_proxy_gap(self):
        r = resolve("SMIDF", {"category": "Small/Mid Blend"}, config=cfg())
        assert r.primary == "VXF"
        assert bench.FLAG_PROXY_GAP in r.flags
        assert any("PROXY_GAP" in d for d in r.disclosures)

    def test_micro_cap(self):
        r = resolve("MICRO", {"category": "Micro-Cap"}, config=cfg())
        assert r.primary == "IWC"

    def test_total_market(self):
        r = resolve("TMKT", {"category": "Total Stock Market"}, config=cfg())
        assert r.primary == "VTI"

    def test_equal_weight(self):
        r = resolve("EQWT", {"category": "Large Blend Equal Weight"}, config=cfg())
        assert r.primary == "RSP"

    def test_intl_small(self):
        r = resolve("ISML", {"category": "Foreign Small/Mid Blend"}, config=cfg())
        assert r.primary == "SCZ"

    def test_global(self):
        r = resolve("GLOB", {"category": "World Large-Stock Blend"}, config=cfg())
        assert r.primary == "ACWI"

    def test_sector_outranks_size(self):
        r = resolve("TECH", {"category": "Technology"}, config=cfg())
        assert r.primary == "XLK" and r.region == "sector"

    def test_bond_unsupported_flag(self):
        r = resolve("BND", {"category": "Intermediate Core Bond"}, config=cfg())
        assert r.primary == "AGG"
        assert bench.FLAG_UNSUPPORTED in r.flags
        assert r.secondary is None  # equity context suppressed


# ============================================================================
#  No silent SPY default — unresolved → VTI + UNRESOLVED (R1)
# ============================================================================


class TestNoSilentDefault:
    def test_unresolved_goes_to_vti_with_flag_not_spy(self):
        r = resolve("MYSTERY", {}, config=cfg())
        assert r.primary == "VTI"
        assert bench.FLAG_UNRESOLVED in r.flags
        assert all(b.symbol not in SPY_LIKE for b in r.benchmarks())

    def test_unresolved_disclosed(self):
        r = resolve("MYSTERY", {}, config=cfg())
        assert any("UNRESOLVED" in d for d in r.disclosures)

    def test_no_matrix_cell_yields_no_spy(self):
        # Even an odd category never yields SPY as a fallback.
        r = resolve("WEIRD", {"category": "Nontraditional Bond-ish Gibberish"}, config=cfg())
        assert r.primary not in {"SPY", "IVV", "VOO"}


# ============================================================================
#  Empirical validation (Layer 3) — synthetic returns
# ============================================================================


class TestEmpiricalValidator:
    def test_validate_keeps_when_chosen_fits(self):
        streams = _streams(["IWO", "IWM", "IWN", "VTI", "ACWX", "IWF", "IWP", "IWD"])
        fund = _track(streams, "IWO")
        r = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                    returns_fetcher=_fetcher(fund, streams))
        assert r.primary == "IWO" and r.validated
        assert bench.FLAG_AUTO_SWITCH not in r.flags

    def test_auto_switch_within_region_for_inferred(self):
        streams = _streams(["IWO", "IWM", "IWN", "VTI", "ACWX", "IWF", "IWP", "IWD", "IWS", "IWR"])
        fund = _track(streams, "IWM")  # a small-blend, one step from small-growth
        r = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                    returns_fetcher=_fetcher(fund, streams))
        assert r.primary == "IWM"
        assert bench.FLAG_AUTO_SWITCH in r.flags

    def test_metadata_conflict_when_returns_track_other_region(self):
        streams = _streams(["IWO", "IWM", "IWN", "VTI", "ACWX", "ACWI", "IWF", "IWP", "IWD"])
        fund = _track(streams, "ACWX")  # intl — implausible for a us-small fund
        r = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                    returns_fetcher=_fetcher(fund, streams))
        assert r.primary == "ACWX"
        assert bench.FLAG_METADATA_CONFLICT in r.flags

    def test_registry_conflict_only_keeps_declared_on_marginal(self):
        # ARTSX is registry-declared IWO; even if a same-region neighbor fits a
        # touch better, the declaration is authoritative (no AUTO_SWITCH).
        streams = _streams(["IWO", "IWM", "IWN", "VTI", "ACWX", "IWF", "IWP", "IWD", "IWS", "IWR"])
        fund = 0.35 * streams["IWO"] + 0.70 * streams["IWM"]  # tracks IWM more
        r = resolve("ARTSX", {"category": "Small Growth"}, config=cfg(),
                    returns_fetcher=_fetcher(fund, streams, fund="ARTSX"))
        assert r.primary == "IWO"                       # declaration kept
        assert bench.FLAG_AUTO_SWITCH not in r.flags

    def test_insufficient_history_unvalidated_keeps_metadata(self):
        short = pd.date_range("2023-01-01", periods=30, freq="W")
        streams = {s: pd.Series(np.random.RandomState(3).normal(0, 0.02, 30), index=short)
                   for s in ["IWO", "IWM", "VTI"]}
        fund = pd.Series(np.random.RandomState(9).normal(0, 0.02, 30), index=short)
        r = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                    returns_fetcher=_fetcher(fund, streams))
        assert r.primary == "IWO"
        assert bench.FLAG_UNVALIDATED in r.flags

    def test_margin_boundary_flips_switch(self):
        # Observe the R² gap between the metadata pick (IWO) and a better-fitting
        # same-region neighbor (IWM), then bracket the margin to flip the switch.
        streams = _streams(["IWO", "IWM", "IWN", "VTI", "ACWX", "IWF", "IWP", "IWD", "IWS", "IWR"])
        fund = 0.30 * streams["IWO"] + 0.75 * streams["IWM"]  # IWM clearly dominant
        probe = resolve("FUND", {"category": "Small Growth"}, config=cfg(validation_margin=0.0),
                        returns_fetcher=_fetcher(fund, streams))
        by = {c.symbol: c.r_squared for c in probe.candidates if c.r_squared is not None}
        gap = by["IWM"] - by["IWO"]
        assert gap > 0
        loose = resolve("FUND", {"category": "Small Growth"},
                        config=cfg(validation_margin=max(gap - 0.02, 0.0)),
                        returns_fetcher=_fetcher(fund, streams))
        tight = resolve("FUND", {"category": "Small Growth"},
                        config=cfg(validation_margin=gap + 0.02),
                        returns_fetcher=_fetcher(fund, streams))
        assert loose.primary == "IWM" and bench.FLAG_AUTO_SWITCH in loose.flags
        assert tight.primary == "IWO" and bench.FLAG_AUTO_SWITCH not in tight.flags


# ============================================================================
#  Precedence: manual override > registry > category > holdings
# ============================================================================


class TestPrecedence:
    def test_manual_override_beats_registry(self):
        r = resolve("ARTSX", {"category": "Small Growth"}, override=["SPY"], config=cfg())
        assert r.primary == "SPY"
        assert r.region_source == "manual override"

    def test_override_still_shows_validation_table(self):
        streams = _streams(["SPY", "IWO", "IWM", "VTI", "IWF"])
        fund = _track(streams, "IWO")  # override SPY fits worse than IWO
        r = resolve("ARTSX", {"category": "Small Growth"}, override=["SPY"], config=cfg(),
                    returns_fetcher=_fetcher(fund, streams, fund="ARTSX"))
        assert r.primary == "SPY"  # override never auto-switched
        assert r.candidates and any(c.r_squared is not None for c in r.candidates)

    def test_registry_beats_category(self):
        # ARTSX registry says small/growth even if a (wrong) category is passed.
        r = resolve("ARTSX", {"category": "Large Blend"}, config=cfg())
        assert r.primary == "IWO" and r.tier_source.startswith("registry")

    def test_holdings_override_tier_on_conflict(self):
        # Category says mid, holdings clearly small → holdings win the tier (R4).
        # Caps sit inside the recalibrated small band (1B ≤ cap < 8B).
        r = resolve("CONF", {"category": "Mid-Cap Blend"},
                    holdings=_holdings((3e9, 0.5), (5e9, 0.5)), config=cfg())
        assert r.tier == "small" and r.primary == "IWM"


# ============================================================================
#  Normalization, determinism, trace completeness
# ============================================================================


class TestRobustness:
    def test_key_normalization_mixed_case(self):
        a = resolve("USFND", {"category": "sMaLl  GROWTH"}, config=cfg())
        assert a.primary == "IWO" and a.tier == "small" and a.style == "growth"

    def test_registry_case_insensitive(self):
        assert resolve("artsx", {}, config=cfg()).primary == "IWO"

    def test_determinism_choice_and_trace(self):
        streams = _streams(["IWO", "IWM", "VTI", "ACWX", "IWF"])
        fund = _track(streams, "IWO")
        one = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                      returns_fetcher=_fetcher(fund, streams)).to_dict()
        two = resolve("FUND", {"category": "Small Growth"}, config=cfg(),
                      returns_fetcher=_fetcher(fund, streams)).to_dict()
        assert one == two

    def test_trace_completeness_schema(self):
        r = resolve("ARTSX", {"category": "Small Growth"}, config=cfg())
        d = r.to_dict()
        for key in ("fund", "primary", "region", "region_source", "tier_source",
                    "style_source", "flags", "trace", "candidates"):
            assert key in d
        assert d["trace"], "every resolution must carry a trace"
        for layer in d["trace"]:
            assert set(layer) >= {"layer", "input", "verdict", "detail"}

    def test_every_resolution_has_a_matrix_or_registry_verdict(self):
        for fund, meta in [("ARTSX", {}), ("PRDSX", {"category": "Small Growth"}),
                           ("MYSTERY", {}), ("BND", {"category": "Core Bond"})]:
            layers = {t.layer for t in resolve(fund, meta, config=cfg()).trace}
            assert "registry" in layers or "matrix" in layers


# ============================================================================
#  Every matrix proxy is a known symbol (no dangling references)
# ============================================================================


class TestMatrixIntegrity:
    def test_all_matrix_proxies_indexed(self):
        matrix = load_matrix()
        index = bench._proxy_index(matrix, "russell")
        # every us/intl/global cell primary + alt must be resolvable in the index
        for region in ("us", "intl", "global"):
            for _tier, row in (matrix.get(region) or {}).items():
                for _style, cell in row.items():
                    if isinstance(cell, dict):
                        for key in ("primary", "alt"):
                            sym = cell.get(key)
                            if sym:
                                assert sym.upper() in index, f"{region}:{sym} missing from index"

    def test_candidate_pool_always_includes_anchors(self):
        pool, _ = build_candidate_pool("FUND", "IWO", "IWM", "us", "small", "growth",
                                       load_matrix(), "russell")
        assert "VTI" in pool and "ACWX" in pool  # anchors present for conflict check

    @pytest.mark.parametrize("tier,chosen,families", [
        # each tier's pool must span multiple DISTINCT index families so Layer 3
        # validates against the whole set, not one index.
        ("small", "IWM", {"IWM", "IJR", "VB", "SCHA"}),   # Russell 2000, S&P 600, CRSP, Schwab
        ("mid", "IWR", {"IWR", "IJH", "VO", "SCHM"}),      # Russell Midcap, S&P 400, CRSP, Schwab
        ("large", "SPY", {"SPY", "IWB", "VV", "SCHX"}),    # S&P 500, Russell 1000, CRSP, Schwab
    ])
    def test_pool_spans_multiple_index_families(self, tier, chosen, families):
        pool, _ = build_candidate_pool("FUND", chosen, None, "us", tier, "blend",
                                       load_matrix(), "russell")
        assert families <= set(pool), f"{tier}: missing {families - set(pool)}"

    def test_pool_dedupes_same_index(self):
        # SPY and IVV are the same index — only one may appear.
        pool, _ = build_candidate_pool("FUND", "SPY", None, "us", "large", "blend",
                                       load_matrix(), "russell")
        assert not ("SPY" in pool and "IVV" in pool)


# ============================================================================
#  Presentation: CLI trace formatter + report rationale block (offline)
# ============================================================================


class TestPresentation:
    def _payload(self):
        streams = _streams(["IWO", "IWM", "VTI", "ACWX", "IWF"])
        fund = _track(streams, "IWO")
        res = resolve("ARTSX", {"category": "Small Growth"}, config=cfg(),
                      returns_fetcher=_fetcher(fund, streams, fund="ARTSX"))
        return {"fund": "ARTSX", "fund_name": "Artisan Small Cap", "category": "Small Growth",
                "family": "russell", "validation_margin": 0.03, "validation_min_obs": 52,
                "resolution": res.to_dict()}

    def test_cli_formatter_has_all_sections(self):
        from fund_analyzer.__main__ import format_benchmark_trace

        text = format_benchmark_trace(self._payload())
        assert "Benchmark resolution for ARTSX" in text
        assert "Region:" in text and "Empirical fit" in text
        assert "PRIMARY: IWO" in text
        assert "registry" in text  # a trace layer

    def test_report_rationale_renders_table_and_flags(self):
        from fund_analyzer.report import builder

        res = self._payload()["resolution"]
        html = "".join(builder._render_benchmark_rationale(res))
        assert "Benchmark rationale" in html
        assert "Empirical fit" in html and "IWO" in html
        assert "Region" in html

    def test_report_rationale_none_is_override_note(self):
        from fund_analyzer.report import builder

        html = "".join(builder._render_benchmark_rationale(None))
        assert "override" in html.lower()
