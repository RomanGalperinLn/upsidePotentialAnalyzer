"""Signal sub-score / composite / roll-up tests (§3–§4) — hand-computed."""

from __future__ import annotations

import pytest

from fund_analyzer.core import (
    SIGNALS_CAVEAT,
    SubScore,
    analyst_subscore,
    composite_score,
    fundamentals_subscore,
    insider_subscore,
    institutional_subscore,
    momentum_subscore,
    percentile_of,
    score_holdings,
)


class TestAnalystSubscore:
    def test_mix_hand_computed(self):
        grades = {"strong_buy": 10, "buy": 20, "hold": 5, "sell": 2, "strong_sell": 1}
        # rating = (20 + 20 − 2 − 2) / (2·38) = 36/76
        s = analyst_subscore(grades, upside=None)
        assert s.available and s.score == pytest.approx(36 / 76)
        assert s.raw["rating_component"] == pytest.approx(36 / 76)

    def test_blend_with_upside(self):
        grades = {"strong_buy": 0, "buy": 10, "hold": 0, "sell": 0, "strong_sell": 0}
        # rating = 10/20 = 0.5; upside 0.25 → component 0.5; blend 0.6·0.5+0.4·0.5
        s = analyst_subscore(grades, upside=0.25)
        assert s.score == pytest.approx(0.5)

    def test_upside_saturates_at_50pct(self):
        s = analyst_subscore(None, upside=2.0)
        assert s.score == pytest.approx(1.0)

    def test_all_sell_is_minus_one(self):
        grades = {"strong_buy": 0, "buy": 0, "hold": 0, "sell": 0, "strong_sell": 7}
        assert analyst_subscore(grades, None).score == pytest.approx(-1.0)

    def test_nothing_unavailable(self):
        s = analyst_subscore(None, None)
        assert not s.available and s.score is None

    def test_tipranks_fields_labeled_passthrough(self):
        grades = {"strong_buy": 1, "buy": 0, "hold": 0, "sell": 0, "strong_sell": 0,
                  "tipranks_successRate": 0.62}
        assert analyst_subscore(grades, None).raw["tipranks_successRate"] == 0.62


class TestInsiderSubscore:
    def test_all_buying_edge(self):
        s = insider_subscore({"buy_volume": 5000, "sell_volume": 0, "buy_count": 3, "sell_count": 0})
        assert s.score == pytest.approx(1.0)

    def test_all_selling_edge(self):
        s = insider_subscore({"buy_volume": 0, "sell_volume": 9000, "buy_count": 0, "sell_count": 4})
        assert s.score == pytest.approx(-1.0)

    def test_net_ratio_hand_computed(self):
        # (3000 − 1000) / 4000 = 0.5
        s = insider_subscore({"buy_volume": 3000, "sell_volume": 1000})
        assert s.score == pytest.approx(0.5)
        assert s.raw["basis"] == "volume"

    def test_count_fallback(self):
        s = insider_subscore({"buy_count": 1, "sell_count": 3})
        assert s.score == pytest.approx(-0.5)
        assert s.raw["basis"] == "count"

    def test_missing_unavailable_with_noise_note(self):
        s = insider_subscore(None)
        assert not s.available and "noisy" in s.note


class TestInstitutionalSubscore:
    def test_rising_hand_computed(self):
        # (2100−2000)/2000 = 0.05 → saturation → +1.0
        s = institutional_subscore({"investors": 2100, "investors_prev": 2000, "as_of": "2026-03-31"})
        assert s.score == pytest.approx(1.0)
        assert s.raw["as_of"] == "2026-03-31"  # lag date carried

    def test_mild_fall(self):
        # (1980−2000)/2000 = −0.01 → /0.05 = −0.2
        s = institutional_subscore({"investors": 1980, "investors_prev": 2000})
        assert s.score == pytest.approx(-0.2)

    def test_missing_prev_unavailable(self):
        assert not institutional_subscore({"investors": 500}).available
        assert not institutional_subscore(None).available


class TestPercentile:
    def test_unique_values(self):
        values = [1.0, 2.0, 3.0, 4.0]
        assert percentile_of(values, 1.0) == pytest.approx(12.5)
        assert percentile_of(values, 4.0) == pytest.approx(87.5)

    def test_ties_share_percentile(self):
        values = [1.0, 2.0, 2.0, 3.0]
        # each 2.0: (1 below + 0.5·2)/4 = 50
        assert percentile_of(values, 2.0) == pytest.approx(50.0)

    def test_single_value_is_median(self):
        assert percentile_of([5.0], 5.0) == pytest.approx(50.0)


class TestFundamentalsSubscore:
    def _peers(self):
        return [
            {"gross_margin": 0.20, "peg": 3.0},
            {"gross_margin": 0.40, "peg": 2.0},
            {"gross_margin": 0.60, "peg": 1.0},
        ]

    def test_cross_sectional_hand_computed(self):
        peers = self._peers()
        own = peers[2]  # best margin (pct 83.33→score .6667), best (lowest) peg
        s = fundamentals_subscore(own, peers)
        # margin pct = (2 + .5)/3·100 = 83.33 → 2·0.8333−1 = 0.6667
        # peg 1.0 pct = 16.67 → inverted 83.33 → 0.6667 ; mean = 0.6667
        assert s.available and s.score == pytest.approx(2 / 3, abs=1e-4)
        assert s.raw["metrics"]["peg"]["percentile"] == pytest.approx(83.33, abs=0.01)

    def test_fewer_than_3_peer_observations_skips_metric(self):
        peers = [{"gross_margin": 0.2}, {"gross_margin": 0.4}]
        s = fundamentals_subscore({"gross_margin": 0.4}, peers)
        assert not s.available  # only metric skipped → nothing to score

    def test_missing_unavailable(self):
        assert not fundamentals_subscore(None, self._peers()).available


class TestMomentumSubscore:
    def test_hand_computed(self):
        # 110/100 − 1 = 0.10 → /0.25 = 0.4
        assert momentum_subscore(110.0, 100.0).score == pytest.approx(0.4)

    def test_saturation(self):
        assert momentum_subscore(200.0, 100.0).score == pytest.approx(1.0)

    def test_missing(self):
        assert not momentum_subscore(None, 100.0).available
        assert not momentum_subscore(100.0, None).available


WEIGHTS = {"analyst": 1.0, "insider": 1.0, "institutional": 1.0,
           "fundamentals": 1.0, "momentum": 1.0}


class TestComposite:
    def test_renormalization_over_available(self):
        subs = [
            SubScore("analyst", 0.6, True),
            SubScore("insider", None, False),  # missing → NOT imputed
            SubScore("institutional", -0.2, True),
        ]
        score = composite_score("AAA", subs, WEIGHTS)
        # weights renormalize to 0.5/0.5 over the two available components
        assert score.composite == pytest.approx(0.5 * 0.6 + 0.5 * -0.2)
        assert score.weights_used == {"analyst": 0.5, "institutional": 0.5}
        # the missing component stays visible in the breakdown
        insider = next(c for c in score.components if c.key == "insider")
        assert insider.available is False

    def test_total_reconstructs_from_shown_parts(self):
        subs = [SubScore("analyst", 0.8, True), SubScore("momentum", 0.2, True)]
        score = composite_score("AAA", subs, {"analyst": 3.0, "momentum": 1.0})
        rebuilt = sum(
            score.weights_used[c.key] * c.score
            for c in score.components
            if c.available
        )
        assert rebuilt == pytest.approx(score.composite)
        assert score.weights_used["analyst"] == pytest.approx(0.75)

    def test_all_missing_composite_none(self):
        subs = [SubScore("analyst", None, False), SubScore("insider", None, False)]
        score = composite_score("AAA", subs, WEIGHTS)
        assert score.composite is None and score.percentile is None

    def test_zero_weight_component_excluded(self):
        subs = [SubScore("analyst", 1.0, True), SubScore("momentum", -1.0, True)]
        score = composite_score("AAA", subs, {"analyst": 1.0, "momentum": 0.0})
        assert score.composite == pytest.approx(1.0)


def _row(symbol, weight, upside=0.10, grades=None, insider=None, inst=None,
         fundamentals=None, price=None, avg200=None):
    return {
        "symbol": symbol, "weight": weight, "upside": upside,
        "grades": grades, "insider": insider, "institutional": inst,
        "fundamentals": fundamentals, "price": price, "price_avg_200": avg200,
    }


class TestScoreHoldings:
    def test_percentile_within_set_and_rollup(self):
        rows = [
            _row("A", 0.4, upside=0.50),   # analyst comp = 1.0
            _row("B", 0.4, upside=0.0),    # analyst comp = 0.0
            _row("C", 0.2, upside=None),   # nothing → unscored
        ]
        scores, rollup = score_holdings(rows, WEIGHTS, enable_momentum=False)
        assert scores["A"].composite == pytest.approx(1.0)
        assert scores["B"].composite == pytest.approx(0.0)
        assert scores["C"].composite is None
        # percentiles within the 2-composite set: A → 75, B → 25
        assert scores["A"].percentile == pytest.approx(75.0)
        assert scores["B"].percentile == pytest.approx(25.0)
        # roll-up: coverage-rescaled over A+B (0.8 weight)
        assert rollup.covered_weight == pytest.approx(0.8)
        assert rollup.avg_percentile == pytest.approx((0.4 * 75 + 0.4 * 25) / 0.8)
        assert rollup.n_scored == 2
        assert rollup.caveat == SIGNALS_CAVEAT

    def test_tallies_are_plain_counts(self):
        rows = [
            _row("A", 0.3, insider={"buy_volume": 100, "sell_volume": 0},
                 inst={"investors": 210, "investors_prev": 200}),
            _row("B", 0.3, insider={"buy_volume": 0, "sell_volume": 100},
                 inst={"investors": 190, "investors_prev": 200}),
        ]
        _scores, rollup = score_holdings(rows, WEIGHTS, enable_momentum=False)
        assert rollup.insider_buying_count == 1
        assert rollup.institutional_rising_count == 1
        assert rollup.bullish_consensus_count == 2  # both have positive upside

    def test_momentum_toggle(self):
        rows = [_row("A", 0.5, upside=None, price=125.0, avg200=100.0)]
        with_m, _ = score_holdings(rows, WEIGHTS, enable_momentum=True)
        without_m, _ = score_holdings(rows, WEIGHTS, enable_momentum=False)
        assert with_m["A"].composite == pytest.approx(1.0)  # momentum only
        assert without_m["A"].composite is None

    def test_fundamentals_peer_set_is_the_fund(self):
        rows = [
            _row("A", 0.2, upside=None, fundamentals={"gross_margin": 0.6}),
            _row("B", 0.2, upside=None, fundamentals={"gross_margin": 0.4}),
            _row("C", 0.2, upside=None, fundamentals={"gross_margin": 0.2}),
        ]
        scores, _ = score_holdings(rows, WEIGHTS, enable_momentum=False)
        assert scores["A"].composite == pytest.approx(2 / 3, abs=1e-4)
        assert scores["C"].composite == pytest.approx(-2 / 3, abs=1e-4)
