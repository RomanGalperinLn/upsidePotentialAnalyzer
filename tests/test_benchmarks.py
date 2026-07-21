"""Size × style benchmark-selection tests — the small/mid-cap fix. Offline."""

from __future__ import annotations

import pytest

from fund_analyzer.benchmarks import (
    DEFAULT_CAP_TIER_BOUNDS,
    Benchmark,
    classify_cap,
    detect_tier_style,
    parse_category,
    select_benchmarks,
    select_with_detection,
    weighted_median,
)

LARGE_CAP_SYMBOLS = {"SPY", "IVV", "IVE", "IVW", "VOO"}


def _primary(picks: list[Benchmark]) -> Benchmark:
    return next((b for b in picks if b.role in ("primary", "override")), picks[0])


def _holdings(*caps_and_weights) -> list[dict]:
    return [
        {"symbol": f"H{i}", "weight": w, "market_cap": c, "flags": []}
        for i, (c, w) in enumerate(caps_and_weights)
    ]


# --- category parsing (§2.1) --------------------------------------------------


class TestParseCategory:
    @pytest.mark.parametrize(
        "text,tier,style",
        [
            ("Small Cap Value", "small", "value"),
            ("Mid-Cap Growth", "mid", "growth"),
            ("Large Blend", "large", "blend"),
            ("SMALL-CAP CORE", "small", "blend"),
            ("Micro Cap", "micro", None),
            ("Mid Cap", "mid", None),
            ("smid blend", "multi", "blend"),
            ("Small/Mid-Cap Value", "multi", "value"),
            ("small & mid growth", "multi", "growth"),
            ("Total Stock Market", "total_market", None),
            ("All-Cap Value", "multi", "value"),
            ("Large Growth", "large", "growth"),
        ],
    )
    def test_tier_and_style(self, text, tier, style):
        assert parse_category(text) == (tier, style)

    def test_none_category(self):
        assert parse_category(None) == (None, None)
        assert parse_category("") == (None, None)

    def test_smid_not_swallowed_by_small(self):
        # "small/mid" must resolve to multi, not small.
        assert parse_category("Small/Mid Blend")[0] == "multi"


# --- weighted median + classification (§2.2) ---------------------------------


class TestWeightedMedianCap:
    def test_uses_median_not_mean(self):
        # 90% weight at $1B, 10% at $3T. Mean ≈ $301B (large); median = $1B.
        pairs = [(0.9, 1e9), (0.1, 3e12)]
        assert weighted_median(pairs) == pytest.approx(1e9)
        mean = sum(w * v for w, v in pairs) / sum(w for w, _ in pairs)
        assert mean > 2e11  # the mean would wrongly say large-cap

    def test_median_crosses_half_weight(self):
        pairs = [(0.2, 1e9), (0.2, 2e9), (0.2, 3e9), (0.4, 8e9)]
        # cumulative crosses 0.5 at the $3B holding.
        assert weighted_median(pairs) == pytest.approx(3e9)

    def test_empty(self):
        assert weighted_median([]) is None
        assert weighted_median([(0.0, 1e9)]) is None

    @pytest.mark.parametrize(
        "cap,tier",
        [(100e6, "micro"), (299e6, "micro"), (300e6, "small"), (1.9e9, "small"),
         (2e9, "mid"), (9e9, "mid"), (10e9, "large"), (3e12, "large")],
    )
    def test_classify_boundaries(self, cap, tier):
        assert classify_cap(cap, DEFAULT_CAP_TIER_BOUNDS) == tier

    def test_classify_none(self):
        assert classify_cap(None, DEFAULT_CAP_TIER_BOUNDS) is None
        assert classify_cap(0, DEFAULT_CAP_TIER_BOUNDS) is None


# --- tier/style resolution (§2) ----------------------------------------------


class TestDetectTierStyle:
    def test_category_only(self):
        det = detect_tier_style({"category": "Small Growth"}, None, DEFAULT_CAP_TIER_BOUNDS)
        assert det.tier == "small" and det.style == "growth"
        assert "stated category" in det.method

    def test_holdings_only(self):
        det = detect_tier_style({}, _holdings((5e9, 0.5), (6e9, 0.5)), DEFAULT_CAP_TIER_BOUNDS)
        assert det.tier == "mid"
        assert "median cap" in det.method

    def test_agreement(self):
        det = detect_tier_style(
            {"category": "Mid-Cap Blend"}, _holdings((5e9, 1.0)), DEFAULT_CAP_TIER_BOUNDS
        )
        assert det.tier == "mid" and det.discrepancy is None
        assert "agree" in det.method

    def test_disagreement_smaller_holdings_win(self):
        # Category says mid; holdings median cap is small ($800M) despite a
        # megacap outlier — smaller-than-stated survives the upward sampling
        # bias, so holdings win and the discrepancy is disclosed (§2.2).
        det = detect_tier_style(
            {"category": "Mid-Cap Blend"},
            _holdings((800e6, 0.3), (900e6, 0.3), (3e12, 0.1), (700e6, 0.3)),
            DEFAULT_CAP_TIER_BOUNDS,
        )
        assert det.tier == "small"
        assert det.discrepancy is not None
        assert "small-cap" in det.discrepancy and "mid-cap" in det.discrepancy

    def test_larger_holdings_than_category_keeps_category(self):
        # A genuine small-cap fund (like VB): its top-weighted holdings have
        # grown into large names, so the holdings median skews LARGE. This is
        # the sampling-bias direction and must NOT override — stated small-cap
        # is kept, with the artifact disclosed. (Regression for the VB bug.)
        det = detect_tier_style(
            {"category": "Small Blend"},
            _holdings((30e9, 0.3), (40e9, 0.3), (35e9, 0.4)),  # median ~$37B
            DEFAULT_CAP_TIER_BOUNDS,
        )
        assert det.tier == "small"  # category retained, NOT large
        assert det.discrepancy is None
        assert det.compromise is not None and "skews larger" in det.compromise

    def test_smaller_holdings_than_category_overrides(self):
        # Holdings SMALLER than stated survive the upward bias → credible.
        det = detect_tier_style(
            {"category": "Large Blend"},
            _holdings((900e6, 0.5), (800e6, 0.5)),
            DEFAULT_CAP_TIER_BOUNDS,
        )
        assert det.tier == "small" and det.discrepancy is not None

    def test_undetermined_falls_back_to_total_market(self):
        det = detect_tier_style({}, None, DEFAULT_CAP_TIER_BOUNDS)
        assert det.tier == "total_market"  # NOT large-cap (§2.3)
        assert "undetermined" in det.method

    def test_smid_straddle_detected(self):
        # Weight split across small and mid, no tier ≥ 60% → multi.
        det = detect_tier_style(
            {}, _holdings((1e9, 0.5), (5e9, 0.5)), DEFAULT_CAP_TIER_BOUNDS
        )
        assert det.tier == "multi"

    def test_style_undetermined_defaults_blend(self):
        det = detect_tier_style({"category": "Small Cap"}, None, DEFAULT_CAP_TIER_BOUNDS)
        assert det.style == "blend" and det.style_resolved is False


# --- the reported bug: small/mid must NOT get a large-cap primary ------------


class TestSizeCorrectPrimary:
    @pytest.mark.parametrize(
        "fund,category,expected",
        [
            ("PENNX", "Mid-Cap Growth", "IJK"),
            ("VMGMX", "Mid-Cap Blend", "IJH"),
            ("MIDVAL", "Mid-Cap Value", "IJJ"),
            ("PRDSX", "Small Growth", "IJT"),
            ("DFSVX", "Small Value", "IJS"),
            ("VSMAX", "Small Blend", "IJR"),
            ("DODGX", "Large Value", "IVE"),
            ("BIGGR", "Large Growth", "IVW"),
        ],
    )
    def test_tier_style_cell_resolves(self, fund, category, expected):
        picks = select_benchmarks(fund, {"category": category})
        assert _primary(picks).symbol == expected

    @pytest.mark.parametrize(
        "fund,category",
        [("PENNX", "Mid-Cap Growth"), ("VMGMX", "Mid-Cap Blend"),
         ("PRDSX", "Small Growth"), ("DFSVX", "Small Value"),
         ("VSMAX", "Small Blend")],
    )
    def test_small_and_mid_never_large_cap_primary(self, fund, category):
        # The bug: these used to resolve to SPY. Explicit regression guard.
        primary = _primary(select_benchmarks(fund, {"category": category}))
        assert primary.symbol not in LARGE_CAP_SYMBOLS, primary.symbol
        assert primary.role == "primary"

    def test_holdings_mislabel_still_avoids_large(self):
        # Fund labeled mid but holdings are small → small primary, not SPY.
        picks = select_benchmarks(
            "FUND", {"category": "Mid-Cap Blend"},
            holdings=_holdings((800e6, 0.5), (900e6, 0.5)),
        )
        assert _primary(picks).symbol == "IJR"  # small blend


# --- secondary broad-market context (§3.6) -----------------------------------


class TestSecondaryContext:
    def test_broad_secondary_present_and_labeled(self):
        picks = select_benchmarks("PRDSX", {"category": "Small Growth"})
        secondary = [b for b in picks if b.role == "secondary"]
        assert secondary and secondary[0].symbol == "VTI"
        assert "context" in secondary[0].rationale
        # The primary (correct-tier), not the broad secondary, is first.
        assert picks[0].role == "primary"

    def test_smid_adds_dominant_tier_secondary(self):
        picks = select_benchmarks(
            "SMIDF", {"category": "SMID Blend"},
            holdings=_holdings((1e9, 0.55), (5e9, 0.45)),  # lean small
        )
        symbols = [b.symbol for b in picks]
        assert "VTI" in symbols  # broad primary/secondary
        assert "IJR" in symbols  # dominant small-cap lean


# --- self-benchmark substitution ---------------------------------------------


class TestSelfBenchmark:
    def test_s_and_p_fund_substitutes_to_total_market(self):
        # VOO tracks the S&P 500 = the large-blend benchmark IVV; substitute.
        picks = select_benchmarks("VOO", {"category": "Large Blend"})
        primary = _primary(picks)
        assert primary.symbol == "VTI"
        assert "itself" in primary.rationale or "tracks" in primary.rationale

    def test_iwm_small_fund_not_benchmarked_against_iwm(self):
        picks = select_benchmarks("IWM", {"category": "Small Blend"})
        # IWM primary would be IJR (S&P 600), a different index — that's fine.
        assert all(b.symbol != "IWM" for b in picks)


# --- non-equity / sector paths preserved (v4) --------------------------------


class TestPreservedPaths:
    def test_bond_fund_gets_agg(self):
        picks = select_benchmarks("BND", {"category": "Intermediate Core Bond"})
        assert picks[0].symbol == "AGG" and picks[0].role == "asset-class"

    def test_international_fund_gets_efa(self):
        picks = select_benchmarks("VEA", {"category": "Foreign Large Blend"})
        assert "EFA" in [b.symbol for b in picks]

    def test_sector_fund_gets_sector_etf(self):
        picks = select_benchmarks(
            "SOXX", {"category": "Technology",
                     "sector_weights": {"technology": 0.92, "energy": 0.08}},
        )
        assert _primary(picks).symbol == "XLK"


# --- override + config --------------------------------------------------------


class TestOverrideAndConfig:
    def test_manual_override_wins(self):
        picks, det = select_with_detection(
            "PRDSX", {"category": "Small Growth"}, override=["QQQ", "IWM"]
        )
        assert [b.symbol for b in picks] == ["QQQ", "IWM"]
        assert all(b.role == "override" for b in picks)
        assert det is None  # detection skipped under override

    def test_custom_matrix(self):
        matrix = {"mid": {"value": "MDYV", "blend": "MDY", "growth": "MDYG"}}
        picks = select_benchmarks("MIDF", {"category": "Mid-Cap Growth"}, benchmark_matrix=matrix)
        assert _primary(picks).symbol == "MDYG"

    def test_custom_cap_bounds_shift_classification(self):
        # Raise the small/mid boundary to $5B → a $3B holding becomes small.
        bounds = {"micro": 300e6, "small": 5e9, "mid": 20e9}
        det = detect_tier_style({}, _holdings((3e9, 1.0)), bounds)
        assert det.tier == "small"


# --- disclosure ---------------------------------------------------------------


class TestDisclosure:
    def test_rationale_names_tier_style_method(self):
        picks = select_benchmarks(
            "FUND", {"category": "Mid-Cap Blend"}, holdings=_holdings((5e9, 1.0))
        )
        rationale = _primary(picks).rationale
        assert "mid-cap" in rationale and "blend" in rationale

    def test_detection_carries_discrepancy_for_report(self):
        _picks, det = select_with_detection(
            "FUND", {"category": "Mid-Cap Blend"},
            holdings=_holdings((800e6, 1.0)),
        )
        assert det.tier == "small"
        assert det.median_cap == pytest.approx(800e6)
        assert det.discrepancy is not None
