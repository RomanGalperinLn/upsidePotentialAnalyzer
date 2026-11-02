"""Audit A8/A9 — the permanent benchmark battery (fixture-backed, offline).

Each row reproduces a real fund the 2026-07 audit found misresolved (or at
risk), with fixtures built from the fund's REAL Morningstar category string
and representative holdings. Assertions are family-level (region+tier+style),
exactly as the audit oracle specifies — a validated same-family proxy swap is
allowed, a family miss is not.

These tests would have caught all three prior regressions:
  * registry funds erroring out when Yahoo has no holdings (WCMIX/VBTLX),
  * the dead category fallback leaving style=blend (FCNTX→SPY),
  * stale cap bounds classifying mid/small funds as large (RPMGX/DFSVX).
"""

from __future__ import annotations

import pytest

from fund_analyzer.benchmark import (
    ResolverConfig,
    load_matrix,
    load_registry,
    resolve,
)


def cfg() -> ResolverConfig:
    return ResolverConfig(matrix=load_matrix(), registry=load_registry())


def _holdings(*cap_weight, us=True):
    suffix = "" if us else ".L"
    return [{"symbol": f"H{i}{suffix}", "weight": w, "market_cap": c}
            for i, (c, w) in enumerate(cap_weight)]


# --- registry-declared funds (Layer 0; no holdings needed) --------------------


class TestRegistryBattery:
    def test_artsx_small_growth(self):
        r = resolve("ARTSX", {}, config=cfg())
        assert r.primary == "IWO"
        assert (r.region, r.tier, r.style) == ("us", "small", "growth")
        assert r.stated == "IWM"

    def test_wcmix_foreign_large_growth_without_holdings(self):
        """The original Critical: registry funds must resolve with NO holdings."""
        r = resolve("WCMIX", {}, holdings=None, config=cfg())
        assert r.primary == "ACWX" and r.region == "intl"

    def test_fcntx_large_growth(self):
        r = resolve("FCNTX", {}, config=cfg())
        assert r.primary == "IWF" and r.style == "growth" and r.stated == "SPY"

    def test_dodgx_large_value(self):
        r = resolve("DODGX", {}, config=cfg())
        assert r.primary == "IWD" and r.style == "value"

    def test_rpmgx_mid_growth_never_large_default(self):
        r = resolve("RPMGX", {}, config=cfg())
        assert r.primary == "IWP" and r.tier == "mid" and r.style == "growth"
        assert r.primary not in ("SPY", "IVV", "VOO")

    def test_dfsvx_small_value(self):
        r = resolve("DFSVX", {}, config=cfg())
        assert r.primary == "IWN" and (r.tier, r.style) == ("small", "value")

    def test_odmax_emerging_markets(self):
        r = resolve("ODMAX", {}, config=cfg())
        assert r.primary in ("EEM", "IEMG", "VWO") and r.region == "intl"

    def test_fsptx_sector_outranks_size_style(self):
        r = resolve("FSPTX", {}, config=cfg())
        assert r.primary == "XLK" and r.region == "sector"

    def test_vbtlx_bond_flagged_unsupported_without_holdings(self):
        r = resolve("VBTLX", {}, holdings=None, config=cfg())
        assert r.primary == "AGG" and r.region == "bond"
        assert "UNSUPPORTED_ASSET_CLASS" in r.flags

    def test_vtsax_total_market(self):
        r = resolve("VTSAX", {}, config=cfg())
        assert r.primary == "VTI" and r.tier == "total_market"

    def test_fismx_intl_small(self):
        r = resolve("FISMX", {}, config=cfg())
        assert r.primary in ("VSS", "SCZ", "GWX") and r.region == "intl"

    def test_spy_degenerate_self_benchmark(self):
        r = resolve("SPY", {"category": "Large Blend"}, config=cfg())
        assert r.primary != "SPY"            # substituted, never fund-vs-itself
        assert any("tracks its own index" in d for d in r.disclosures)

    def test_qqq_degenerate_structural_flag(self):
        # The Part 1 root cause, now a policy: QQQ is its own index → the machine
        # flag fires (not just a disclosure), so consumers suppress structurally.
        r = resolve("QQQ", {"category": "Large Growth"}, config=cfg())
        from fund_analyzer.benchmark import FLAG_DEGENERATE
        assert r.degenerate and FLAG_DEGENERATE in r.flags
        assert r.primary.upper() != "QQQ" and r.self_index.upper() == "QQQ"
        assert r.asset_class == "equity"

    @pytest.mark.parametrize("fund", ["QQQ", "SPY", "VOO", "VTI", "IVV"])
    def test_sp_and_nasdaq_trackers_all_degenerate(self, fund):
        # Same degeneracy across S&P-500 trackers with DIFFERENT tickers and the
        # Nasdaq-100 tracker — detected structurally, not by ticker equality.
        r = resolve(fund, {"category": "Large Blend"}, config=cfg())
        assert r.degenerate and r.primary.upper() != fund.upper()

    def test_bond_fund_asset_class_and_no_equity_metrics(self):
        r = resolve("VBTLX", {}, holdings=None, config=cfg())
        assert r.asset_class == "fixed income"        # not equity (§2.2)
        assert "UNSUPPORTED_ASSET_CLASS" in r.flags   # equity-only analytics suppressed

    def test_international_fund_states_currency_treatment(self):
        r = resolve("FISMX", {}, config=cfg())
        assert r.region == "intl"
        assert "unhedged" in r.currency_treatment.lower()
        assert r.currency_mismatch_possible

    def test_us_fund_currency_single(self):
        r = resolve("VTSAX", {}, config=cfg())
        assert "single-currency" in r.currency_treatment.lower()
        assert not r.currency_mismatch_possible


# --- inference battery (registry-miss path: category + holdings layers) -------


class TestInferenceBattery:
    """The same funds WITHOUT their registry rows — the inference layers must
    land in the right family on their own (this is every fund the registry
    doesn't know)."""

    def _cfg_no_registry(self):
        return ResolverConfig(matrix=load_matrix(), registry={})

    def test_small_growth_category(self):
        r = resolve("XSMGX", {"category": "Small Growth"}, config=self._cfg_no_registry())
        assert (r.region, r.tier, r.style) == ("us", "small", "growth")
        assert r.primary == "IWO"

    def test_foreign_large_growth_short_circuits_us_matrix(self):
        r = resolve("XFLGX", {"category": "Foreign Large Growth"}, config=self._cfg_no_registry())
        assert r.region == "intl"
        assert r.primary not in ("SPY", "IWF", "VUG", "IVW")

    def test_mid_growth_category(self):
        r = resolve("XMGX", {"category": "Mid-Cap Growth"}, config=self._cfg_no_registry())
        assert r.tier == "mid" and r.style == "growth" and r.primary == "IWP"

    def test_modern_mid_cap_fund_from_holdings_only(self):
        """RPMGX's audit failure: median cap $37.7B must classify MID, not large
        (old bounds: mid capped at $10B — decades stale)."""
        r = resolve("XMIDX", {}, holdings=_holdings(
            (25e9, 0.3), (38e9, 0.4), (44e9, 0.3)), config=self._cfg_no_registry())
        assert r.tier == "mid"
        assert r.primary not in ("SPY", "IVV", "VOO")

    def test_modern_small_cap_fund_from_holdings_only(self):
        """DFSVX-shaped: single-digit-billion caps are SMALL today, not mid/large."""
        r = resolve("XSMLX", {}, holdings=_holdings(
            (2.5e9, 0.4), (4e9, 0.3), (6e9, 0.3)), config=self._cfg_no_registry())
        assert r.tier == "small"

    def test_sector_category(self):
        r = resolve("XTEKX", {"category": "Technology"}, config=self._cfg_no_registry())
        assert r.region == "sector" and r.primary == "XLK"

    def test_bond_category(self):
        r = resolve("XBNDX", {"category": "Intermediate Core Bond"}, config=self._cfg_no_registry())
        assert r.region == "bond" and "UNSUPPORTED_ASSET_CLASS" in r.flags

    def test_no_signal_falls_to_total_market_never_spy(self):
        r = resolve("XNONE", {}, holdings=None, config=self._cfg_no_registry())
        assert r.primary == "VTI"
        assert "UNRESOLVED" in " ".join(r.flags)


# --- low-confidence validation margin (audit F-4) -----------------------------


class TestLowConfidenceValidation:
    def _returns(self, series_map):
        import numpy as np
        import pandas as pd

        idx = pd.bdate_range("2023-01-06", periods=160, freq="W-FRI")
        rng = np.random.RandomState(7)
        base = rng.normal(0.002, 0.02, len(idx))
        out = {}
        for sym, (corr_seed, noise) in series_map.items():
            extra = np.random.RandomState(corr_seed).normal(0, noise, len(idx))
            out[sym] = pd.Series(base + extra, index=idx)
        return out

    def test_defaulted_blend_does_not_outstick_clear_best(self):
        """Style defaulted → the empirical best must win (FCNTX kept SPY while
        the whole growth family fit better; the full 0.03 margin protected it)."""
        # fund tracks "GROW" almost exactly; "BLND" is close but worse by ~0.01-0.03
        series = self._returns({
            "XLCF": (1, 0.001), "GROW": (1, 0.004), "BLND": (2, 0.012),
        })
        fetch = lambda s: series.get(s)  # noqa: E731

        matrix = {
            "us": {"large": {"blend": {"primary": "BLND", "name": "Blend Idx"},
                             "growth": {"primary": "GROW", "name": "Growth Idx"}}},
            "anchors": {"us": {"proxy": "VTI", "name": "Total Market"}},
        }
        r = resolve("XLCF", {}, holdings=_holdings((300e9, 0.5), (400e9, 0.5)),
                    config=ResolverConfig(matrix=matrix, registry={}),
                    returns_fetcher=fetch)
        # metadata pick would be BLND (style defaulted to blend); low-confidence
        # margin lets the clearly-better GROW take primary.
        assert r.primary == "GROW"
        assert "AUTO_SWITCH" in r.flags
