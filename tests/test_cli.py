"""CLI smoke tests via typer's runner: table/json/csv paths, exit codes, --file,
compare merging. Offline — the DataService network layer is monkeypatched."""
import json
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

import spyglass.cli as cli
from spyglass.fetch.holdings import FundLookupError, HoldingsResult, NotAFundError
from spyglass.models import Holding, PriceTarget, Quote

runner = CliRunner()
NOW = datetime.now(timezone.utc)

FUNDS = {
    "VOO": HoldingsResult("VOO", "Vanguard S&P 500 ETF", "ETF", [
        Holding("NVDA", "NVDA", "NVIDIA Corp", 0.075, "equity"),
        Holding("AAPL", "AAPL", "Apple Inc", 0.066, "equity"),
        Holding("2330.TW", "2330.TW", "TSMC", 0.02, "equity"),
    ], [], 0.99),
    "QQQ": HoldingsResult("QQQ", "Invesco QQQ", "ETF", [
        Holding("NVDA", "NVDA", "NVIDIA Corp", 0.09, "equity"),
        Holding("MSFT", "MSFT", "Microsoft Corp", 0.08, "equity"),
    ], [], 0.99),
}
QUOTES = {
    "NVDA": Quote("NVDA", 200.0, "USD", NOW),
    "AAPL": Quote("AAPL", 300.0, "USD", NOW),
    "MSFT": Quote("MSFT", 400.0, "USD", NOW),
    "2330.TW": Quote("2330.TW", 2000.0, "TWD", NOW),
}
TARGETS = {
    "NVDA": PriceTarget("NVDA", 260.0, None, None, None, 50, None, "yfinance", NOW),
    "AAPL": PriceTarget("AAPL", 315.0, None, None, None, 43, None, "yfinance", NOW),
    "MSFT": PriceTarget("MSFT", 500.0, None, None, None, 55, None, "yfinance", NOW),
    # 2330.TW deliberately uncovered
}


@pytest.fixture(autouse=True)
def offline_service(monkeypatch, tmp_path):
    import spyglass.service as svc
    from rich.console import Console
    monkeypatch.setattr(cli, "console", Console(width=250))   # no cell truncation

    def fake_holdings(self, fund, top_n):
        if fund == "AAPL":
            raise NotAFundError("AAPL is a stock, not a fund — SPYGLASS analyzes funds")
        if fund not in FUNDS:
            raise FundLookupError(f"{fund}: not found on Yahoo Finance")
        return FUNDS[fund]

    monkeypatch.setattr(svc.DataService, "holdings", fake_holdings)
    monkeypatch.setattr(svc.DataService, "quote", lambda self, s: QUOTES.get(s))
    monkeypatch.setattr(svc.DataService, "target", lambda self, s: TARGETS.get(s))
    monkeypatch.chdir(tmp_path)                        # isolate aliases.toml / exports
    yield


def test_table_output_and_exit_0():
    result = runner.invoke(cli.app, ["main", "VOO"])
    assert result.exit_code == 0
    assert "VOO" in result.output
    assert "Caveats" in result.output                  # mandatory footer present
    assert "no coverage" in result.output              # 2330.TW rendered honestly


def test_json_format_is_pure_json():
    result = runner.invoke(cli.app, ["main", "VOO", "--format", "json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)                # must parse — no rich noise
    assert payload["schema_version"] == 1
    fund = payload["funds"][0]
    assert fund["fund_symbol"] == "VOO"
    assert fund["covered_count"] == 2 and fund["total_count"] == 3
    # full precision, not rounded: (0.075*0.30 + 0.066*0.05) / 0.141
    expected = (0.075 * (260 / 200 - 1) + 0.066 * (315 / 300 - 1)) / (0.075 + 0.066)
    assert abs(fund["weighted_upside_covered"] - expected) < 1e-12


def test_csv_format():
    result = runner.invoke(cli.app, ["main", "VOO", "--format", "csv"])
    assert result.exit_code == 0
    lines = result.stdout.strip().splitlines()
    assert lines[0].startswith("fund,rank,raw_symbol")
    assert len(lines) == 4                             # header + 3 holdings
    assert any(",no_coverage," in ln for ln in lines)


def test_export_writes_file(tmp_path):
    result = runner.invoke(cli.app, ["main", "VOO", "--export", "csv", "--out",
                                     str(tmp_path / "out")])
    assert result.exit_code == 0
    files = list((tmp_path / "out").glob("*.csv"))
    assert len(files) == 1 and "VOO" in files[0].name


def test_not_a_fund_exit_3():
    result = runner.invoke(cli.app, ["main", "AAPL"])
    assert result.exit_code == 3


def test_mixed_batch_exit_1():
    result = runner.invoke(cli.app, ["main", "VOO", "FAKETICK"])
    assert result.exit_code == 1
    assert "VOO" in result.output                      # good fund still reported


def test_no_funds_exit_2():
    result = runner.invoke(cli.app, ["main"])
    assert result.exit_code == 2


def test_file_input_with_comments(tmp_path):
    f = tmp_path / "funds.txt"
    f.write_text("# my funds\nVOO   # sp500\n\nQQQ\n")
    result = runner.invoke(cli.app, ["main", "--file", str(f)])
    assert result.exit_code == 0
    assert "VOO" in result.output and "QQQ" in result.output


def test_compare_merges_and_shows_overlap():
    result = runner.invoke(cli.app, ["compare", "VOO", "QQQ", "--alloc", "60,40"])
    assert result.exit_code == 0
    assert "PORTFOLIO" in result.output
    assert "Overlapping top holdings" in result.output
    assert "NVDA" in result.output                     # the overlap
    # merged NVDA weight = 0.6*0.075 + 0.4*0.09 = 0.081
    assert "8.10%" in result.output


def test_compare_bad_alloc_exit_2():
    assert runner.invoke(cli.app, ["compare", "VOO", "QQQ", "--alloc", "60"]).exit_code == 2
    assert runner.invoke(cli.app, ["compare", "VOO"]).exit_code == 2


def test_aliases_toml_applied_and_flagged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "aliases.toml").write_text('"2330.TW" = "MSFT"\n')
    result = runner.invoke(cli.app, ["main", "VOO"])
    assert result.exit_code == 0
    assert "aliased" in result.output                  # flag rendered
