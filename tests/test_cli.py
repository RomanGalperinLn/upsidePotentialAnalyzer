"""CLI tests — YahooProvider is monkeypatched out, so no network is used."""

from __future__ import annotations

import json

import pytest

import fund_analyzer.__main__ as cli
from fund_analyzer.core import Holding

from .conftest import FakeProvider, equity_quote


@pytest.fixture
def fake_provider(monkeypatch):
    provider = FakeProvider(
        fund_type="ETF",
        holdings=[Holding("AAA", 0.30), Holding("BBB", 0.20)],
        quotes={
            "AAA": equity_quote("AAA", price=100.0, target=110.0),
            "BBB": equity_quote("BBB", price=50.0, target=60.0),
        },
    )
    monkeypatch.setattr(cli, "YahooProvider", lambda cache=None: provider)
    return provider


class TestMain:
    def test_happy_path_exit_zero(self, fake_provider, capsys):
        assert cli.main(["QQQ", "--delay", "0"]) == 0
        out = capsys.readouterr().out
        assert "Blended upside" in out
        assert "Coverage:" in out

    def test_input_normalized(self, fake_provider, capsys):
        assert cli.main([" $qqq ", "--delay", "0"]) == 0
        assert "QQQ" in capsys.readouterr().out

    def test_fund_name_rejected_exit_one(self, capsys):
        assert cli.main(["vanguard growth fund"]) == 1
        assert "Enter a ticker, not a fund name." in capsys.readouterr().err

    def test_stock_rejected_exit_one(self, fake_provider, capsys):
        fake_provider.fund_type = "EQUITY"
        assert cli.main(["AAPL", "--delay", "0"]) == 1
        assert "is a stock, not a fund" in capsys.readouterr().err

    def test_unknown_ticker_exit_one(self, fake_provider, capsys):
        fake_provider.holdings = []
        assert cli.main(["ZZZZZZ", "--delay", "0"]) == 1
        err = capsys.readouterr().err
        assert err.startswith("Error:")
        assert len(err.strip().splitlines()) == 1  # one-line, no traceback

    def test_prompts_when_no_ticker(self, fake_provider, capsys, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda prompt: "qqq")
        assert cli.main(["--delay", "0"]) == 0
        assert "Blended upside" in capsys.readouterr().out

    def test_empty_prompt_exit_one(self, fake_provider, capsys, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda prompt: "  ")
        assert cli.main(["--delay", "0"]) == 1
        assert "No ticker provided." in capsys.readouterr().err

    def test_json_and_csv_written(self, fake_provider, tmp_path, capsys):
        json_path = tmp_path / "out.json"
        csv_path = tmp_path / "out.csv"
        code = cli.main(
            ["QQQ", "--delay", "0", "--json", str(json_path), "--csv", str(csv_path)]
        )
        assert code == 0
        data = json.loads(json_path.read_text())
        assert data["fund"] == "QQQ"
        assert csv_path.read_text().startswith("symbol,")

    def test_invalid_top_exit_one(self, fake_provider, capsys):
        assert cli.main(["QQQ", "--top", "0", "--delay", "0"]) == 1
        assert "--top" in capsys.readouterr().err
