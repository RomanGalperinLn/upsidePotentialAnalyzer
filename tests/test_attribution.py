"""Phase 1 tests (§8.1) — return-attribution math (pure, deterministic)."""

from __future__ import annotations

import pytest

from fund_analyzer import attribution
from fund_analyzer.report.narrative import check_compliance


ROWS = [
    {"symbol": "AAA", "weight": 0.40, "name": "Alpha", "upside": 0.10},
    {"symbol": "BBB", "weight": 0.30, "name": "Beta", "upside": 0.05},
    {"symbol": "CCC", "weight": 0.20, "name": "Gamma", "upside": -0.02},
    {"symbol": "DDD", "weight": 0.10, "name": "Delta", "upside": 0.20},
]


class TestContributionMath:
    def test_contribution_is_weight_times_return(self):
        rets = {"AAA": 0.25, "BBB": -0.10, "CCC": 0.05, "DDD": 0.40}
        att = attribution.compute_attribution(ROWS, rets, window="1Y")
        by = {c.symbol: c for c in att.contributions}
        assert by["AAA"].contribution == pytest.approx(0.40 * 0.25)   # 0.10
        assert by["BBB"].contribution == pytest.approx(0.30 * -0.10)  # -0.03
        assert by["DDD"].contribution == pytest.approx(0.10 * 0.40)   # 0.04

    def test_top_contributors_and_detractors_ordering(self):
        rets = {"AAA": 0.25, "BBB": -0.10, "CCC": 0.05, "DDD": 0.40}
        att = attribution.compute_attribution(ROWS, rets, window="1Y")
        # contributions: AAA 0.10, DDD 0.04, CCC 0.01, BBB -0.03
        tops = [c.symbol for c in att.top_contributors(2)]
        assert tops == ["AAA", "DDD"]
        dets = [c.symbol for c in att.top_detractors(2)]
        assert dets == ["BBB"]            # only one negative contributor

    def test_reconciliation_residual(self):
        rets = {"AAA": 0.25, "BBB": -0.10, "CCC": 0.05, "DDD": 0.40}
        # analyzed Σ contribution = 0.10 - 0.03 + 0.01 + 0.04 = 0.12
        att = attribution.compute_attribution(ROWS, rets, window="1Y", fund_window_return=0.15)
        assert att.sum_contributions == pytest.approx(0.12)
        assert att.residual == pytest.approx(0.15 - 0.12)   # the "other"/tail line
        assert att.analyzed_weight == pytest.approx(1.0)

    def test_window_selection_changes_results(self):
        # the "best" holding over window A differs from window B (constructed)
        rets_1m = {"AAA": -0.05, "BBB": 0.30, "CCC": 0.0, "DDD": 0.0}   # BBB leads
        rets_1y = {"AAA": 0.50, "BBB": 0.02, "CCC": 0.0, "DDD": 0.0}    # AAA leads
        a = attribution.compute_attribution(ROWS, rets_1m, window="1M")
        b = attribution.compute_attribution(ROWS, rets_1y, window="1Y")
        assert a.top_contributors(1)[0].symbol == "BBB"
        assert b.top_contributors(1)[0].symbol == "AAA"
        assert a.window == "1M" and b.window == "1Y"

    def test_insufficient_history_excluded_and_disclosed(self):
        rets = {"AAA": 0.25, "BBB": None, "CCC": 0.05}   # BBB missing, DDD absent
        att = attribution.compute_attribution(ROWS, rets, window="1Y")
        symbols = {c.symbol for c in att.contributions}
        assert "BBB" not in symbols and "DDD" not in symbols
        excluded = {e["symbol"] for e in att.excluded}
        assert "BBB" in excluded                    # explicit None → disclosed
        assert all("history" in e["reason"] for e in att.excluded)

    def test_non_equity_and_nonpositive_weight_excluded(self):
        rows = ROWS + [{"symbol": "CASH", "weight": 0.05, "flags": ["non-equity"]},
                       {"symbol": "SHORT", "weight": -0.02}]
        att = attribution.compute_attribution(rows, {"AAA": 0.1, "BBB": 0.1, "CCC": 0.1, "DDD": 0.1,
                                                     "CASH": 0.0, "SHORT": 0.1}, window="1Y")
        syms = {c.symbol for c in att.contributions}
        assert "CASH" not in syms and "SHORT" not in syms


class TestForwardContrast:
    def test_upside_carried_alongside_contribution(self):
        # §2.4: realized contribution and forward upside side by side
        rets = {"AAA": 0.25, "BBB": 0.05, "CCC": 0.05, "DDD": 0.40}
        att = attribution.compute_attribution(ROWS, rets)
        aaa = next(c for c in att.contributions if c.symbol == "AAA")
        assert aaa.upside == 0.10          # forward, from the row
        assert aaa.contribution == pytest.approx(0.10)   # backward


class TestCompliance:
    def test_labels_and_caveat_clean(self):
        assert check_compliance(attribution.contributor_label("1Y")) == []
        assert check_compliance(attribution.detractor_label("1Y")) == []
        assert check_compliance(attribution.ATTRIBUTION_CAVEAT) == []
        # explicitly no "best"/"top pick" wording
        assert "best" not in attribution.contributor_label("1Y").lower()
        assert "past" in attribution.contributor_label("1Y")

    def test_serialized_dict_shape(self):
        att = attribution.compute_attribution(ROWS, {"AAA": 0.1, "BBB": 0.1, "CCC": 0.1, "DDD": 0.1},
                                              window="3M", fund_window_return=0.08)
        d = att.to_dict(n=2)
        assert d["window"] == "3M" and "top_contributors" in d and "top_detractors" in d
        assert d["caveat"] == attribution.ATTRIBUTION_CAVEAT
        assert d["residual"] is not None


# --- Phase 6 (§8.7): report attribution panel + contribution column ---------

class TestReportPanel:
    def test_attribution_panel_renders_and_is_clean(self):
        from fund_analyzer.report import builder
        att = attribution.compute_attribution(
            ROWS, {"AAA": 0.25, "BBB": -0.10, "CCC": 0.05, "DDD": 0.40},
            window="1Y", fund_window_return=0.15).to_dict(n=3)
        html = "".join(builder._render_attribution({"attribution": att}))
        assert "Return attribution" in html
        assert "Top contributors (past 1Y)" in html and "Top detractors" in html
        assert "AAA" in html                      # top contributor present
        assert check_compliance(html) == []       # no banned phrases in the panel
        assert "best" not in html.lower()

    def test_panel_absent_without_data(self):
        from fund_analyzer.report import builder
        assert builder._render_attribution({}) == []

    def test_contribution_column_in_holdings_header(self):
        from fund_analyzer.report import builder
        data = {"analysis": {"rows_ext": [{"symbol": "AAA", "weight": 0.4, "contribution": 0.1,
                                           "upside": 0.05, "price": 10, "target": 11}]},
                "attribution": {"window": "1Y"}}
        html = "".join(builder._render_holdings(data))
        assert ">Contribution (1Y)<" in html and ">Realized<" in html
