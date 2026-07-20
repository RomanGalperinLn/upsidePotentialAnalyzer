"""Cross-fund screener tests (§5, §8) — offline, fake FMP, static chains."""

from __future__ import annotations

import pytest

import fund_analyzer.engine as engine_mod
from fund_analyzer.config import Config
from fund_analyzer.core import (
    Criterion,
    FundAnalyzerError,
    Holding,
    UniverseRow,
    apply_screen,
    build_universe,
    screen_from_dict,
    screen_to_dict,
    sort_universe,
)
from fund_analyzer.engine import run_screen, screen_criteria_from_simple
from fund_analyzer.providers.base import HoldingsResult
from fund_gui_logic import screener_csv_text, screener_row_values, screener_sort_rows

from .test_fmp import KEY
from .test_signals_engine import _fake_client


@pytest.fixture
def config(monkeypatch):
    cfg = Config(fmp_api_key=KEY, fmp_call_budget=500, max_workers=2)
    monkeypatch.setattr(engine_mod, "_config", cfg)
    yield cfg
    monkeypatch.setattr(engine_mod, "_config", None)


class TestBuildUniverse:
    def test_dedup_with_membership_annotation(self):
        universe = build_universe(
            {
                "QQQ": [Holding("NVDA", 0.08), Holding("BRK.B", 0.02)],
                "VUG": [Holding("NVDA", 0.05), Holding("BRK-B", 0.03)],
            }
        )
        by_symbol = {r.symbol: r for r in universe}
        nvda = by_symbol["NVDA"]
        assert sorted(nvda.memberships) == [("QQQ", 0.08), ("VUG", 0.05)]
        assert nvda.aggregate_weight == pytest.approx(0.13)
        # BRK.B and BRK-B canonicalize to ONE row across funds
        assert by_symbol["BRK-B"].aggregate_weight == pytest.approx(0.05)
        assert universe[0].symbol == "NVDA"  # ordered by aggregate weight

    def test_empty_symbols_dropped(self):
        universe = build_universe({"F": [Holding("", 0.05), Holding("A", 0.01)]})
        assert [r.symbol for r in universe] == ["A"]


def _row(symbol, **data) -> UniverseRow:
    row = UniverseRow(symbol=symbol, memberships=[("F", 0.1)])
    row.data = data
    return row


class TestCriteria:
    def test_and_or_combinations(self):
        rows = [
            _row("A", upside=0.20, insider=0.5),
            _row("B", upside=0.05, insider=0.5),
            _row("C", upside=0.20, insider=-0.5),
        ]
        criteria = [Criterion("upside", ">=", 0.10), Criterion("insider", ">", 0.0)]
        assert [r.symbol for r in apply_screen(rows, criteria, "all")] == ["A"]
        assert [r.symbol for r in apply_screen(rows, criteria, "any")] == ["A", "B", "C"]

    def test_na_never_passes_threshold_by_default(self):
        rows = [_row("A", upside=None), _row("B", upside=0.2)]
        matched = apply_screen(rows, [Criterion("upside", ">", 0.0)], "all")
        assert [r.symbol for r in matched] == ["B"]  # n/a ≠ zero (§5.4)

    def test_include_na_lets_missing_rows_through(self):
        rows = [_row("A", upside=None), _row("B", upside=0.2)]
        matched = apply_screen(
            rows, [Criterion("upside", ">", 0.0, include_na=True)], "all"
        )
        assert [r.symbol for r in matched] == ["A", "B"]

    def test_sector_contains(self):
        rows = [_row("A", sector="Information Technology"), _row("B", sector="Energy")]
        matched = apply_screen(rows, [Criterion("sector", "contains", "tech")], "all")
        assert [r.symbol for r in matched] == ["A"]

    def test_unknown_field_or_op_fail_loudly(self):
        with pytest.raises(FundAnalyzerError, match="Unknown screen field"):
            Criterion("nope", ">", 0)
        with pytest.raises(FundAnalyzerError, match="Unknown operator"):
            Criterion("upside", "~=", 0)

    def test_sort_missing_values_last(self):
        rows = [_row("A", upside=None), _row("B", upside=0.1), _row("C", upside=0.3)]
        ordered = sort_universe(rows, "upside")
        assert [r.symbol for r in ordered] == ["C", "B", "A"]

    def test_simple_criteria_builder(self):
        criteria = screen_criteria_from_simple(
            insider_buying=True, inst_rising=True, upside_min_pct="10",
            percentile_min="60",
        )
        assert len(criteria) == 4
        upside = next(c for c in criteria if c.field == "upside")
        assert upside.value == pytest.approx(0.10)


class TestSavedScreens:
    def test_round_trip(self):
        criteria = [Criterion("insider", ">", 0.0), Criterion("upside", ">=", 0.1, True)]
        raw = screen_to_dict("insider-buys", criteria, "all", "percentile")
        name, restored, match, sort = screen_from_dict(raw)
        assert name == "insider-buys" and match == "all" and sort == "percentile"
        assert restored[1].include_na is True
        assert restored[0].op == ">"

    def test_save_load_via_config_file(self, config, monkeypatch, tmp_path):
        target = tmp_path / "config.json"
        monkeypatch.setattr("fund_analyzer.config.config_path", lambda: target)
        from fund_analyzer.engine import load_screen, save_screen

        save_screen(screen_to_dict("s1", [Criterion("upside", ">", 0.1)], "all", "upside"))
        assert load_screen("s1") is not None
        assert load_screen("nope") is None
        import json

        stored = json.loads(target.read_text())
        assert stored["saved_screens"][0]["name"] == "s1"


class _StaticChain:
    name = "static"

    def __init__(self, registry):
        self._registry = registry

    def covers(self, ticker):
        return ticker in self._registry

    def fetch(self, ticker):
        holdings = self._registry.get(ticker)
        if holdings is None:
            return None
        return HoldingsResult(holdings=holdings, source="static", full=True, as_of=None)


class TestRunScreen:
    def _chain(self):
        return [
            _StaticChain(
                {
                    "QQQ": [Holding("AAA", 0.08, asset_class="Equity"),
                            Holding("BBB", 0.05, asset_class="Equity")],
                    "VUG": [Holding("AAA", 0.06, asset_class="Equity"),
                            Holding("CCC", 0.04, asset_class="Equity")],
                }
            )
        ]

    def test_deduped_union_with_membership(self, config):
        outcome = run_screen(
            ["qqq", "vug"], [], client=_fake_client(), holdings_chain=self._chain()
        )
        assert outcome["available"] and outcome["universe_size"] == 3
        top = outcome["rows"][0]
        assert top["symbol"] == "AAA"
        assert set(top["funds"]) == {"QQQ", "VUG"}
        assert top["aggregate_weight"] == pytest.approx(0.14)

    def test_criteria_filter_applies(self, config):
        outcome = run_screen(
            ["QQQ", "VUG"],
            [Criterion("insider", ">", 0.0)],  # fake client: all positive
            client=_fake_client(),
            holdings_chain=self._chain(),
        )
        assert outcome["matched"] == 3
        negative = run_screen(
            ["QQQ", "VUG"],
            [Criterion("insider", "<", 0.0)],
            client=_fake_client(),
            holdings_chain=self._chain(),
        )
        assert negative["matched"] == 0

    def test_cost_governor_blocks_then_confirms(self, config):
        config.fmp_call_budget = 5  # 3 symbols × 8 = 24 > 5
        client = _fake_client()
        outcome = run_screen(["QQQ", "VUG"], [], client=client, holdings_chain=self._chain())
        assert outcome["available"] is False and outcome["over_budget"]
        assert outcome["estimated_calls"] == 24
        assert client.call_count == 0
        confirmed = run_screen(
            ["QQQ", "VUG"], [], client=client, holdings_chain=self._chain(),
            confirm_over_budget=True,
        )
        assert confirmed["available"] is True

    def test_upside_computed_from_fmp_quote(self, config):
        outcome = run_screen(
            ["QQQ"], [], client=_fake_client(), holdings_chain=self._chain()
        )
        row = outcome["rows"][0]
        # fake quote: price 100, targetMedian 120 → +20%
        assert row["upside"] == pytest.approx(0.20)
        assert row["breakdown"] is not None  # reconstructable (§1.1)

    def test_explicit_fmp_without_key_raises(self, config, monkeypatch):
        # Plain "no key" now screens via the free Yahoo source; only an
        # explicit signals_provider="fmp" without a key is an error.
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        config.fmp_api_key = ""
        config.signals_provider = "fmp"
        with pytest.raises(ValueError, match="no FMP key is configured"):
            run_screen(["QQQ"], [], holdings_chain=self._chain())


class TestScreenerDisplayHelpers:
    def test_row_values_na_visible(self):
        values = screener_row_values(
            {"symbol": "A", "funds": ["QQQ"], "aggregate_weight": 0.08,
             "upside": None, "percentile": 75.0, "insider": 0.5,
             "institutional": None, "sector": None}
        )
        assert values[3] == "n/a" and values[6] == "n/a" and values[7] == "—"

    def test_sort_rows(self):
        rows = [
            {"symbol": "A", "upside": None}, {"symbol": "B", "upside": 0.1},
            {"symbol": "C", "upside": 0.3},
        ]
        assert [r["symbol"] for r in screener_sort_rows(rows, "upside")] == ["C", "B", "A"]

    def test_csv_roundtrip(self):
        text = screener_csv_text(
            {"rows": [{"symbol": "A", "funds": ["QQQ", "VUG"],
                       "aggregate_weight": 0.14, "upside": 0.2}]}
        )
        assert text.splitlines()[0].startswith("symbol,funds")
        assert "QQQ+VUG" in text


class TestScreenCli:
    def test_cli_screen_prints_table(self, config, capsys, monkeypatch):
        import fund_analyzer.__main__ as cli

        outcome = {
            "available": True, "funds": ["QQQ"], "universe_size": 1, "matched": 1,
            "warnings": [], "actual_calls": 8,
            "rows": [{"symbol": "AAA", "funds": ["QQQ"], "aggregate_weight": 0.08,
                      "upside": 0.2, "percentile": 50.0, "insider": 0.5,
                      "institutional": 1.0, "sector": "Tech"}],
        }
        monkeypatch.setattr(engine_mod, "run_screen", lambda *a, **k: outcome)
        assert cli.main(["screen", "--funds", "QQQ", "--insider-buying"]) == 0
        out = capsys.readouterr().out
        assert "AAA" in out and "factor screen" in out

    def test_cli_requires_funds(self, config, capsys):
        import fund_analyzer.__main__ as cli

        assert cli.main(["screen", "--insider-buying"]) == 1
        assert "--funds is required" in capsys.readouterr().err
