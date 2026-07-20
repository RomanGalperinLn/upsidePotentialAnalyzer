"""Hand-computed fixtures for the v4 analytics (§16). Pure, offline."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import analytics as an
from fund_analyzer.benchmarks import BROAD_ALTERNATE, select_benchmarks


def series(values, start="2024-01-05", freq="W-FRI") -> pd.Series:
    index = pd.date_range(start=start, periods=len(values), freq=freq)
    return pd.Series([float(v) for v in values], index=index)


def daily(values, start="2024-01-01") -> pd.Series:
    index = pd.bdate_range(start=start, periods=len(values))
    return pd.Series([float(v) for v in values], index=index)


class TestSeriesPrep:
    def test_rebase_to_100(self):
        out = an.rebase(series([50, 55, 45]))
        assert out.iloc[0] == pytest.approx(100.0)
        assert out.iloc[1] == pytest.approx(110.0)
        assert out.iloc[2] == pytest.approx(90.0)

    def test_align_inner_joins_on_common_dates(self):
        a = pd.Series([1.0, 2.0, 3.0], index=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]))
        b = pd.Series([9.0, 8.0], index=pd.to_datetime(["2024-01-03", "2024-01-05"]))
        aa, bb = an.align(a, b)
        # Only 2024-01-03 is common — a holiday in one market cannot invent
        # a return in the other.
        assert list(aa.index.strftime("%Y-%m-%d")) == ["2024-01-03"]
        assert aa.iloc[0] == 2.0 and bb.iloc[0] == 9.0

    def test_align_never_forward_fills(self):
        a = series([100, 101, 102, 103])
        b = series([100, 101]).reindex(a.index)  # trailing NaNs
        aa, bb = an.align(a, b)
        assert len(aa) == 2  # gap dropped, not filled

    def test_returns_frequency_resampling(self):
        prices = daily(list(range(100, 130)))  # 30 business days
        weekly = an.to_returns(prices, "weekly")
        dailyr = an.to_returns(prices, "daily")
        assert len(weekly) < len(dailyr)

    def test_tz_aware_index_normalized(self):
        idx = pd.date_range("2024-01-05", periods=3, freq="W-FRI", tz="America/New_York")
        out = an.to_series(pd.Series([1.0, 2.0, 3.0], index=idx))
        assert out.index.tz is None


class TestReturnMeasures:
    def test_total_return(self):
        assert an.total_return(series([100, 150])) == pytest.approx(0.5)

    def test_cagr_is_geometric_not_arithmetic(self):
        # 100 → 121 over exactly 2 years ⇒ CAGR 10%, not (21%/2)=10.5%
        idx = pd.to_datetime(["2022-01-01", "2024-01-01"])
        prices = pd.Series([100.0, 121.0], index=idx)
        assert an.cagr(prices) == pytest.approx(0.10, abs=1e-3)

    def test_window_slice_1y(self):
        prices = daily([100 + i for i in range(400)])
        sliced = an.window_slice(prices, "1Y")
        span_days = (sliced.index[-1] - sliced.index[0]).days
        assert 360 <= span_days <= 370

    def test_return_table_active_return(self):
        fund = series([100, 110, 120])
        bench = series([100, 105, 110])
        rows = an.return_table(fund, {"SPY": bench}, windows=("MAX",))
        row = rows[0]
        assert row["fund"] is not None
        assert row["active"]["SPY"] == pytest.approx(row["fund"] - row["benchmarks"]["SPY"])

    def test_insufficient_history_returns_none(self):
        assert an.period_return(series([100]), "1Y") is None


class TestRegression:
    def test_beta_alpha_r2_known_answer(self):
        # Construct asset = 2×bench exactly ⇒ beta 2, R² 1, alpha 0.
        rng = np.linspace(-0.03, 0.05, 40)
        bench = pd.Series(rng, index=pd.date_range("2024-01-05", periods=40, freq="W-FRI"))
        asset = bench * 2.0
        result = an.regress(asset, bench, risk_free_annual=0.0, frequency="weekly")
        assert result.beta == pytest.approx(2.0)
        assert result.r_squared == pytest.approx(1.0)
        assert result.alpha_annual == pytest.approx(0.0, abs=1e-9)
        assert result.reliable is True

    def test_alpha_captured(self):
        bench = pd.Series(
            np.linspace(-0.02, 0.04, 40),
            index=pd.date_range("2024-01-05", periods=40, freq="W-FRI"),
        )
        asset = bench * 1.0 + 0.001  # +10bp per week of pure alpha
        result = an.regress(asset, bench, frequency="weekly")
        assert result.beta == pytest.approx(1.0)
        # annualized: (1.001)^52 − 1 ≈ 5.33%
        assert result.alpha_annual == pytest.approx((1.001) ** 52 - 1.0, rel=1e-6)

    def test_short_history_returns_none_with_note(self):
        idx = pd.date_range("2024-01-05", periods=5, freq="W-FRI")
        a = pd.Series([0.01] * 5, index=idx)
        result = an.regress(a, a, frequency="weekly")
        assert result.beta is None
        assert "insufficient" in result.note
        assert result.reliable is False

    def test_low_r2_marked_unreliable(self):
        rng = np.random.default_rng(7)  # seeded → deterministic test
        idx = pd.date_range("2024-01-05", periods=60, freq="W-FRI")
        bench = pd.Series(rng.normal(0, 0.02, 60), index=idx)
        asset = pd.Series(rng.normal(0, 0.02, 60), index=idx)  # independent
        result = an.regress(asset, bench, frequency="weekly")
        assert result.r_squared < 0.5
        assert result.reliable is False

    def test_scenario_table_is_beta_times_grid(self):
        rows = an.scenario_table(1.25, grid=(-0.20, 0.0, 0.10))
        assert rows[0]["fund_move"] == pytest.approx(-0.25)
        assert rows[1]["fund_move"] == pytest.approx(0.0)
        assert rows[2]["fund_move"] == pytest.approx(0.125)

    def test_scenario_table_none_beta(self):
        assert all(r["fund_move"] is None for r in an.scenario_table(None))


class TestRiskStats:
    def test_annualized_volatility(self):
        # constant ±1% alternating: stdev of [0.01,-0.01,...] ≈ 0.01 (ddof=1)
        values = pd.Series([0.01, -0.01] * 20)
        vol = an.annualized_volatility(values, "weekly")
        assert vol == pytest.approx(values.std(ddof=1) * math.sqrt(52))

    def test_sharpe_zero_rf(self):
        r = pd.Series([0.01] * 30)
        assert an.sharpe_ratio(r, 0.0, "weekly") is None  # zero deviation

    def test_sharpe_known(self):
        r = pd.Series([0.02, -0.01] * 15)
        expected = r.mean() / r.std(ddof=1) * math.sqrt(52)
        assert an.sharpe_ratio(r, 0.0, "weekly") == pytest.approx(expected)

    def test_sortino_penalizes_only_downside(self):
        r = pd.Series([0.03, -0.01] * 15)
        sortino = an.sortino_ratio(r, 0.0, "weekly")
        sharpe = an.sharpe_ratio(r, 0.0, "weekly")
        assert sortino is not None and sortino > sharpe  # upside not penalized

    def test_max_drawdown_with_dates(self):
        prices = series([100, 120, 60, 80])  # peak 120 → trough 60 = −50%
        magnitude, peak, trough = an.max_drawdown(prices)
        assert magnitude == pytest.approx(-0.5)
        assert peak == "2024-01-12" and trough == "2024-01-19"

    def test_tracking_error_and_information_ratio(self):
        idx = pd.date_range("2024-01-05", periods=30, freq="W-FRI")
        bench = pd.Series([0.01] * 30, index=idx)
        fund = pd.Series([0.02, 0.00] * 15, index=idx)
        active = fund - bench
        assert an.tracking_error(fund, bench, "weekly") == pytest.approx(
            active.std(ddof=1) * math.sqrt(52)
        )
        assert an.information_ratio(fund, bench, "weekly") == pytest.approx(
            active.mean() / active.std(ddof=1) * math.sqrt(52)
        )

    def test_capture_ratios(self):
        idx = pd.date_range("2024-01-05", periods=8, freq="W-FRI")
        bench = pd.Series([0.02, 0.02, -0.02, -0.02, 0.04, 0.04, -0.04, -0.04], index=idx)
        fund = bench * 0.5  # captures half of everything
        up, down = an.capture_ratios(fund, bench)
        assert up == pytest.approx(0.5) and down == pytest.approx(0.5)

    def test_var_historical_vs_normal(self):
        rng = np.random.default_rng(3)
        returns = pd.Series(rng.normal(0, 0.02, 200))
        hist = an.value_at_risk(returns, 0.95, 1, "weekly", "historical")
        norm = an.value_at_risk(returns, 0.95, 1, "weekly", "normal")
        assert hist is not None and norm is not None
        assert hist > 0 and norm > 0

    def test_var_fat_tail_exceeds_normal(self):
        # Fat tail BEYOND the confidence level: 2% of observations crash 30%,
        # measured at 99%. The empirical quantile sits inside the crash
        # cluster while the gaussian assumption smooths it away — the
        # documented reason both numbers are printed side by side.
        values = [0.005] * 196 + [-0.30] * 4
        returns = pd.Series(values)
        hist = an.value_at_risk(returns, 0.99, 1, "weekly", "historical")
        norm = an.value_at_risk(returns, 0.99, 1, "weekly", "normal")
        assert hist > norm

    def test_constant_series_never_explodes_ratios(self):
        # A constant series has a sample stdev of ~1e-18, not 0.0. An exact
        # zero-check would let that through and yield a Sharpe near 4e16.
        constant = pd.Series([0.01] * 30)
        assert an.sharpe_ratio(constant, 0.0, "weekly") is None
        assert an.sortino_ratio(constant, 0.0, "weekly") is None
        assert an.information_ratio(constant, constant, "weekly") is None
        assert an.regress(constant, constant, frequency="weekly").beta is None

    def test_var_short_series_none(self):
        assert an.value_at_risk(pd.Series([0.01] * 5)) is None

    def test_risk_stats_suite_populates(self):
        prices = daily([100 * (1.001**i) + (i % 7) for i in range(300)])
        bench = daily([100 * (1.0008**i) + (i % 5) for i in range(300)])
        stats = an.risk_stats(prices, bench, risk_free_annual=0.04, frequency="weekly")
        assert stats.volatility is not None
        assert stats.max_drawdown is not None
        assert stats.tracking_error is not None
        assert stats.risk_free_annual == 0.04
        assert stats.observations > 20

    def test_correlation_matrix_and_average(self):
        base = daily([100 + i for i in range(120)])
        holdings = {
            "A": base,
            "B": base * 1.5,          # perfectly correlated
            "C": daily([100 + (i % 11) for i in range(120)]),
        }
        symbols, matrix, average = an.correlation_matrix(holdings, "weekly")
        assert symbols == ["A", "B", "C"]
        assert matrix[0][1] == pytest.approx(1.0, abs=1e-6)
        assert average is not None

    def test_correlation_needs_two_series(self):
        symbols, matrix, average = an.correlation_matrix({"A": daily([1, 2, 3])})
        assert matrix == [] and average is None


class TestWeightedAggregation:
    def test_harmonic_differs_from_naive_mean(self):
        # 50% at P/E 10, 50% at P/E 100.
        # Arithmetic mean = 55 (overstated by the outlier).
        # Harmonic = 1 / (0.5/10 + 0.5/100) = 1/0.055 ≈ 18.18 — correct.
        pairs = [("A", 10.0, 0.5), ("B", 100.0, 0.5)]
        harmonic = an.weighted_harmonic(pairs)
        assert harmonic.value == pytest.approx(1.0 / (0.5 / 10 + 0.5 / 100))
        assert harmonic.value == pytest.approx(18.1818, abs=1e-3)
        naive = (10.0 + 100.0) / 2
        assert abs(harmonic.value - naive) > 30  # materially different

    def test_harmonic_excludes_loss_makers(self):
        pairs = [("A", 20.0, 0.5), ("LOSS", None, 0.3), ("NEG", -5.0, 0.2)]
        result = an.weighted_harmonic(pairs)
        assert result.value == pytest.approx(20.0)  # only A contributes
        assert result.excluded == 2
        assert set(result.excluded_symbols) == {"LOSS", "NEG"}
        assert result.covered_weight == pytest.approx(0.5)

    def test_harmonic_all_excluded(self):
        result = an.weighted_harmonic([("A", None, 0.5)])
        assert result.value is None and result.included == 0

    def test_weighted_mean_hand_computed(self):
        # (0.6·0.30 + 0.4·0.10) / 1.0 = 0.22
        pairs = [("A", 0.30, 0.6), ("B", 0.10, 0.4)]
        assert an.weighted_mean(pairs).value == pytest.approx(0.22)

    def test_weighted_mean_excludes_missing_not_zero(self):
        pairs = [("A", 0.30, 0.5), ("B", None, 0.5)]
        result = an.weighted_mean(pairs)
        assert result.value == pytest.approx(0.30)  # NOT 0.15
        assert result.excluded == 1

    def test_roe_negative_equity_exclusion(self):
        # A negative ROE (negative equity) must not drag the aggregate.
        pairs = [("GOOD", 0.25, 0.5), ("NEGEQ", -3.0, 0.5)]
        included = an.weighted_mean(pairs, allow_negative=False)
        assert included.value == pytest.approx(0.25)
        assert included.excluded_symbols == ["NEGEQ"]
        # With negatives allowed the number would be badly distorted:
        assert an.weighted_mean(pairs, allow_negative=True).value == pytest.approx(-1.375)

    def test_dividend_weighting_with_non_payer_zero(self):
        # A non-payer is a real 0%, not missing — it DOES dilute the yield.
        pairs = [("PAYER", 0.04, 0.5), ("NONPAYER", 0.0, 0.5)]
        assert an.weighted_mean(pairs).value == pytest.approx(0.02)

    def test_dupont(self):
        assert an.dupont(0.2, 0.5, 3.0) == pytest.approx(0.30)
        assert an.dupont(None, 0.5, 3.0) is None

    def test_expected_income(self):
        assert an.expected_income_per_10k(0.0325) == pytest.approx(325.0)


class TestTechnicals:
    def test_sma(self):
        assert an.sma(daily([1, 2, 3, 4, 5]), 5) == pytest.approx(3.0)
        assert an.sma(daily([1, 2]), 5) is None

    def test_rsi_all_gains_is_100(self):
        assert an.rsi(daily(list(range(1, 40))), 14) == pytest.approx(100.0)

    def test_rsi_all_losses_is_zero(self):
        assert an.rsi(daily(list(range(40, 1, -1))), 14) == pytest.approx(0.0, abs=1e-6)

    def test_rsi_midrange_for_alternating(self):
        values = [100 + (2 if i % 2 else 0) for i in range(40)]
        rsi = an.rsi(daily(values), 14)
        assert 40 < rsi < 60

    def test_macd_zero_for_flat_series(self):
        result = an.macd(daily([100.0] * 60))
        assert result["macd"] == pytest.approx(0.0)
        assert result["histogram"] == pytest.approx(0.0)

    def test_macd_positive_for_uptrend(self):
        assert an.macd(daily([100 + i for i in range(60)]))["macd"] > 0

    def test_momentum_12_1_excludes_last_month(self):
        idx = pd.bdate_range(end="2026-07-01", periods=300)
        # Flat for a year then a spike in the final month: 12-1 must ignore it.
        values = [100.0] * 280 + [200.0] * 20
        prices = pd.Series(values, index=idx)
        assert an.momentum_12_1(prices) == pytest.approx(0.0, abs=1e-9)

    def test_technicals_bundle(self):
        prices = daily([100 + i * 0.5 for i in range(300)])
        result = an.technicals(prices)
        assert result["sma_50"] is not None and result["sma_200"] is not None
        assert result["cross_state"] == "50-day above 200-day"
        assert result["pct_from_52w_high"] == pytest.approx(0.0, abs=1e-9)
        assert result["rsi_14"] is not None

    def test_technicals_empty_safe(self):
        result = an.technicals(pd.Series(dtype="float64"))
        assert result["price"] is None and result["observations"] == 0


class TestBenchmarkSelection:
    def test_large_blend_gets_broad_market(self):
        picks = select_benchmarks("VOO", {"category": "Large Blend"})
        assert picks[0].symbol == "SPY"
        assert "S&P 500" in picks[0].rationale

    def test_self_benchmark_substituted(self):
        picks = select_benchmarks("SPY", {"category": "Large Blend"})
        assert picks[0].symbol == BROAD_ALTERNATE
        assert "itself" in picks[0].rationale  # §3.3 disclosed, not silent

    def test_growth_category_adds_style_benchmark(self):
        picks = select_benchmarks("VUG", {"category": "Large Growth"})
        symbols = [p.symbol for p in picks]
        assert "SPY" in symbols and "IVW" in symbols

    def test_bond_fund_skips_equity_broad(self):
        picks = select_benchmarks("BND", {"category": "Intermediate Core Bond"})
        assert [p.symbol for p in picks] == ["AGG"]

    def test_sector_concentration_adds_sector_etf(self):
        picks = select_benchmarks(
            "SOXX",
            {"category": "Technology", "sector_weights": {"technology": 0.92, "energy": 0.08}},
        )
        assert "XLK" in [p.symbol for p in picks]

    def test_override_wins(self):
        picks = select_benchmarks("QQQ", {"category": "Large Growth"}, override=["IWM", "EFA"])
        assert [p.symbol for p in picks] == ["IWM", "EFA"]
        assert all("configuration" in p.rationale for p in picks)

    def test_unknown_category_falls_back_with_reason(self):
        picks = select_benchmarks("XYZ", {})
        assert picks[0].symbol == "SPY"
        assert "unavailable" in picks[0].rationale

    def test_never_benchmarks_against_itself_via_category(self):
        picks = select_benchmarks("XLK", {"category": "Technology"})
        assert "XLK" not in [p.symbol for p in picks]
