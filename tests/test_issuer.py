"""Offline tests for the issuer full-holdings provider (§1). No network."""

from __future__ import annotations

from pathlib import Path

import pytest

from fund_analyzer.cache import Cache
from fund_analyzer.core import (
    Holding,
    select_analyzed,
)
from fund_analyzer.providers.issuer_holdings import (
    IssuerHoldingsProvider,
    is_equity_asset_class,
    load_registry,
    parse_ark_csv,
    parse_invesco_csv,
    parse_invesco_json,
    parse_ishares_csv,
    parse_ssga_xlsx,
)

DATA = Path(__file__).parent / "data"


# --- iShares CSV (preamble + quoted footer + Asset Class + negative cash) ---


class TestIsharesParser:
    @pytest.fixture(scope="class")
    def parsed(self):
        text = (DATA / "ishares_sample.csv").read_text()
        return parse_ishares_csv(text)

    def test_row_count_stops_before_footer(self, parsed):
        holdings, _ = parsed
        assert len(holdings) == 11  # data rows only; footer lines excluded

    def test_as_of_parsed_from_preamble(self, parsed):
        _, as_of = parsed
        assert as_of == "Jul 17, 2026"

    def test_weights_are_fractions(self, parsed):
        holdings, _ = parsed
        nvda = next(h for h in holdings if h.symbol == "NVDA")
        assert nvda.weight == pytest.approx(0.076)

    def test_negative_weight_carried_with_sign(self, parsed):
        holdings, _ = parsed
        usd = next(h for h in holdings if h.symbol == "USD")
        assert usd.weight == pytest.approx(-0.0005)
        assert usd.asset_class == "Cash"
        assert not is_equity_asset_class(usd.asset_class)

    def test_cash_and_futures_classified_non_equity(self, parsed):
        holdings, _ = parsed
        assert not is_equity_asset_class(
            next(h for h in holdings if h.symbol == "XTSLA").asset_class
        )
        assert not is_equity_asset_class(
            next(h for h in holdings if h.symbol == "ESM6").asset_class
        )

    def test_equity_rows_classified_equity(self, parsed):
        holdings, _ = parsed
        assert is_equity_asset_class(
            next(h for h in holdings if h.symbol == "AAPL").asset_class
        )

    def test_sector_captured(self, parsed):
        holdings, _ = parsed
        assert next(h for h in holdings if h.symbol == "NVDA").sector == (
            "Information Technology"
        )

    def test_dotted_and_international_symbols_kept_verbatim(self, parsed):
        holdings, _ = parsed
        symbols = [h.symbol for h in holdings]
        assert "BRK.B" in symbols  # dot preserved; quote layer handles retry
        assert "7203" in symbols

    def test_header_scan_survives_longer_preamble(self):
        text = (DATA / "ishares_sample.csv").read_text()
        shifted = "Extra Row,1\nAnother,2\n" + text  # preamble grows
        holdings, as_of = parse_ishares_csv(shifted)
        assert len(holdings) == 11
        assert as_of == "Jul 17, 2026"

    def test_headerless_garbage_raises(self):
        with pytest.raises(ValueError, match="no header row"):
            parse_ishares_csv("just,some\nrandom,junk\n")


# --- SSGA XLSX --------------------------------------------------------------


class TestSsgaParser:
    @pytest.fixture(scope="class")
    def parsed(self):
        return parse_ssga_xlsx((DATA / "ssga_sample.xlsx").read_bytes())

    def test_rows_stop_at_footer(self, parsed):
        holdings, _ = parsed
        assert len(holdings) == 8

    def test_as_of(self, parsed):
        assert parsed[1] == "16-Jul-2026"

    def test_percent_weights_to_fractions(self, parsed):
        holdings, _ = parsed
        assert holdings[0].symbol == "NVDA"
        assert holdings[0].weight == pytest.approx(0.07753349)

    def test_cash_and_futures_classified(self, parsed):
        holdings, _ = parsed
        cash = next(h for h in holdings if h.symbol == "CASH_USD")
        fut = next(h for h in holdings if "FUT" in h.symbol)
        assert cash.asset_class == "Cash"
        assert fut.asset_class == "Futures"
        assert not is_equity_asset_class(cash.asset_class)
        assert not is_equity_asset_class(fut.asset_class)

    def test_sector_captured_and_dash_is_none(self, parsed):
        holdings, _ = parsed
        assert next(h for h in holdings if h.symbol == "NVDA").sector == (
            "Information Technology"
        )
        assert next(h for h in holdings if h.symbol == "CASH_USD").sector is None


# --- Invesco CSV ------------------------------------------------------------


class TestInvescoParser:
    @pytest.fixture(scope="class")
    def parsed(self):
        return parse_invesco_csv((DATA / "invesco_sample.csv").read_text())

    def test_rows(self, parsed):
        holdings, _ = parsed
        assert len(holdings) == 11

    def test_padded_tickers_stripped(self, parsed):
        holdings, _ = parsed
        assert holdings[0].symbol == "NVDA"  # source cell is "NVDA   "

    def test_as_of_from_date_column(self, parsed):
        assert parsed[1] == "07/17/2026"

    def test_cash_row_classified(self, parsed):
        holdings, _ = parsed
        cash = holdings[-1]
        assert cash.asset_class == "Cash"
        assert not is_equity_asset_class(cash.asset_class)

    def test_weights_fractions(self, parsed):
        holdings, _ = parsed
        assert holdings[0].weight == pytest.approx(0.0758)


# --- Invesco JSON (dng-api; replaced the retired CSV download) --------------


class TestInvescoJsonParser:
    """Fixture is a trimmed copy of the live QQQ response (2026-10-30): three
    stocks, an ADR, a cash line, an index future, ticker-less collateral, and a
    zero-position currency row with a null weight."""

    @pytest.fixture(scope="class")
    def parsed(self):
        return parse_invesco_json((DATA / "invesco_sample.json").read_text())

    def test_null_weight_row_skipped(self, parsed):
        holdings, _ = parsed
        assert len(holdings) == 7                      # 8 rows, USDPDV has no weight
        assert "USDPDV" not in {h.symbol for h in holdings}

    def test_weights_are_fractions(self, parsed):
        holdings, _ = parsed
        assert holdings[0].symbol == "AAPL"
        assert holdings[0].weight == pytest.approx(0.08169369)   # 8.169369 %

    def test_as_of_is_iso_business_date(self, parsed):
        assert parsed[1] == "2026-10-30"               # effectiveBusinessDate, ISO for turnover

    def test_adr_is_equity(self, parsed):
        holdings, _ = parsed
        asml = next(h for h in holdings if h.symbol == "ASML")
        assert is_equity_asset_class(asml.asset_class)

    def test_non_equity_rows_classified(self, parsed):
        holdings, _ = parsed
        by = {h.symbol or h.name: h.asset_class for h in holdings}
        assert by["USD"] == "Cash"                     # "Currency" would otherwise be priced
        assert by["NQZ6"] == "Futures"
        assert not is_equity_asset_class(by["USD"])
        assert not is_equity_asset_class(by["NQZ6"])
        collateral = next(h for h in holdings if not h.symbol)
        assert collateral.asset_class == "Collateral"
        assert not is_equity_asset_class(collateral.asset_class)

    def test_no_holdings_list_raises(self):
        with pytest.raises(ValueError):
            parse_invesco_json('{"cusip": "QQQ"}')

    def test_html_bot_wall_raises(self):
        with pytest.raises(ValueError):
            parse_invesco_json("<!DOCTYPE html><html></html>")

    def test_registry_points_qqq_at_json_api(self):
        from fund_analyzer.providers.issuer_holdings import load_registry
        entry = load_registry()["QQQ"]
        assert entry["format"] == "invesco_json"
        assert "dng-api.invesco.com" in entry["url"]


# --- ARK CSV ----------------------------------------------------------------


class TestArkParser:
    @pytest.fixture(scope="class")
    def parsed(self):
        return parse_ark_csv((DATA / "ark_sample.csv").read_text())

    def test_rows_stop_at_disclaimer_footer(self, parsed):
        holdings, _ = parsed
        assert len(holdings) == 8

    def test_as_of_from_date_column(self, parsed):
        assert parsed[1] == "07/17/2026"

    def test_percent_string_weights_to_fractions(self, parsed):
        holdings, _ = parsed
        assert holdings[0].symbol == "TSLA"
        assert holdings[0].weight == pytest.approx(0.1040)

    def test_money_market_row_classified_cash(self, parsed):
        holdings, _ = parsed
        goldman = next(h for h in holdings if "GOLDMAN" in (h.name or ""))
        assert goldman.asset_class == "Cash"
        assert goldman.symbol == ""  # empty ticker preserved
        assert not is_equity_asset_class(goldman.asset_class)

    def test_empty_ticker_equity_rows_kept(self, parsed):
        # Foreign lines/warrants have a name but no US ticker — real
        # positions, kept visible; their quote lookup degrades to n/a.
        holdings, _ = parsed
        brera = next(h for h in holdings if "BRERA" in (h.name or ""))
        assert brera.weight == pytest.approx(0.0003)
        assert is_equity_asset_class(brera.asset_class)

    def test_no_sector_column_yields_none(self, parsed):
        holdings, _ = parsed
        assert all(h.sector is None for h in holdings)

    def test_headerless_garbage_raises(self):
        with pytest.raises(ValueError, match="no header row"):
            parse_ark_csv("nothing,to,see\nhere,at,all\n")


def test_shipped_registry_loads_and_covers_new_funds():
    registry = load_registry()
    for ticker in ("SPY", "QQQ", "DIA", "XLU", "ARKK", "ARKQ"):
        assert ticker in registry, f"{ticker} missing from shipped registry"
    assert registry["ARKK"]["format"] == "ark_csv"
    assert registry["DIA"]["format"] == "ssga_xlsx"
    # Every shipped entry must reference an implemented parser.
    from fund_analyzer.providers.issuer_holdings import PARSERS

    assert all(entry["format"] in PARSERS for entry in registry.values())


# --- Provider: registry, cache, fallback ------------------------------------


def _provider_with(fixture: str, fmt: str, tmp_path, fail: bool = False):
    payload = (DATA / fixture).read_bytes()
    calls = {"n": 0}

    def fetcher(url: str) -> bytes:
        calls["n"] += 1
        if fail:
            raise OSError("connection refused")
        return payload

    provider = IssuerHoldingsProvider(
        cache=Cache(tmp_path),
        registry={"FUND": {"issuer": "test", "format": fmt, "url": "https://x/{ticker}"}},
        fetcher=fetcher,
    )
    return provider, calls


class TestIssuerProvider:
    def test_registered_ticker_served_full(self, tmp_path):
        provider, _ = _provider_with("ishares_sample.csv", "ishares_csv", tmp_path)
        result = provider.fetch("fund")  # case-insensitive lookup
        assert result is not None and result.full
        assert result.as_of == "Jul 17, 2026"
        assert len(result.holdings) == 11
        assert "issuer file (test)" == result.source

    def test_unregistered_ticker_returns_none(self, tmp_path):
        provider, _ = _provider_with("ishares_sample.csv", "ishares_csv", tmp_path)
        assert provider.fetch("ZZZT") is None

    def test_download_failure_retries_once_then_none(self, tmp_path):
        provider, calls = _provider_with(
            "ishares_sample.csv", "ishares_csv", tmp_path, fail=True
        )
        assert provider.fetch("FUND") is None
        assert calls["n"] == 2  # one retry, then give up (chain falls back)

    def test_html_bot_wall_returns_none(self, tmp_path):
        provider = IssuerHoldingsProvider(
            cache=Cache(tmp_path),
            registry={"FUND": {"issuer": "t", "format": "ishares_csv", "url": "u"}},
            fetcher=lambda url: b"<!DOCTYPE html><html>blocked</html>",
        )
        assert provider.fetch("FUND") is None

    def test_comment_prefixed_bot_wall_detected(self, tmp_path):
        # Invesco's wall opens with an HTML comment, not <!DOCTYPE (seen live).
        wall = b"<!--\n* SPA language shim\n-->\n<!DOCTYPE html>\n<html lang='en'>x</html>"
        provider = IssuerHoldingsProvider(
            cache=Cache(tmp_path),
            registry={"FUND": {"issuer": "t", "format": "invesco_csv", "url": "u"}},
            fetcher=lambda url: wall,
        )
        assert provider.fetch("FUND") is None

    def test_unparseable_content_never_cached(self, tmp_path):
        # A junk (non-HTML, non-parseable) response must not be memoized:
        # the next run should re-download rather than replay the failure.
        calls = {"n": 0}
        payloads = [b"garbage,that,is,not,holdings", (DATA / "ishares_sample.csv").read_bytes()]

        def fetcher(url: str) -> bytes:
            payload = payloads[min(calls["n"], 1)]
            calls["n"] += 1
            return payload

        provider = IssuerHoldingsProvider(
            cache=Cache(tmp_path),
            registry={"FUND": {"issuer": "t", "format": "ishares_csv", "url": "u"}},
            fetcher=fetcher,
        )
        assert provider.fetch("FUND") is None  # junk → parse fails, NOT cached
        result = provider.fetch("FUND")  # re-downloads, now good
        assert result is not None and len(result.holdings) == 11
        assert calls["n"] == 2

    def test_file_cached_for_reruns(self, tmp_path):
        provider, calls = _provider_with("ishares_sample.csv", "ishares_csv", tmp_path)
        provider.fetch("FUND")
        provider.fetch("FUND")
        assert calls["n"] == 1  # second fetch served from cache

    def test_xlsx_binary_roundtrips_through_cache(self, tmp_path):
        provider, calls = _provider_with("ssga_sample.xlsx", "ssga_xlsx", tmp_path)
        first = provider.fetch("FUND")
        second = provider.fetch("FUND")
        assert calls["n"] == 1
        assert [h.symbol for h in second.holdings] == [h.symbol for h in first.holdings]

    def test_unknown_format_returns_none(self, tmp_path):
        provider = IssuerHoldingsProvider(
            cache=Cache(tmp_path),
            registry={"FUND": {"issuer": "t", "format": "nope", "url": "u"}},
            fetcher=lambda url: b"x",
        )
        assert provider.fetch("FUND") is None

    def test_covers_reflects_registry(self, tmp_path):
        provider, _ = _provider_with("ishares_sample.csv", "ishares_csv", tmp_path)
        assert provider.covers("fund") is True  # case-insensitive
        assert provider.covers("ZZZT") is False


# --- Depth selection (§1.6) -------------------------------------------------


def _flat_holdings(n: int, weight: float) -> list[Holding]:
    return [Holding(f"S{i}", weight) for i in range(n)]


class TestSelectAnalyzed:
    def test_coverage_target_cuts_at_cumulative_weight(self):
        holdings = [Holding("A", 0.50), Holding("B", 0.30), Holding("C", 0.15), Holding("D", 0.04)]
        analyzed, desc = select_analyzed(holdings, {"coverage_target": 0.90})
        assert [h.symbol for h in analyzed] == ["A", "B", "C"]  # cum 0.95 ≥ 0.90
        assert "95.0% of fund" in desc

    def test_top_k(self):
        analyzed, desc = select_analyzed(_flat_holdings(30, 0.01), {"top_k": 5})
        assert len(analyzed) == 5
        assert "top 5" in desc

    def test_cap_at_50_names(self):
        analyzed, desc = select_analyzed(
            _flat_holdings(400, 0.0025), {"coverage_target": 0.99}
        )
        assert len(analyzed) == 50  # cap hit before coverage target
        assert "cap 50" in desc

    def test_sorted_descending_and_negatives_never_selected(self):
        holdings = [
            Holding("SMALL", 0.01),
            Holding("NEG", -0.02),
            Holding("BIG", 0.60),
            Holding("MID", 0.35),
        ]
        analyzed, _ = select_analyzed(holdings, {"coverage_target": 0.90})
        assert [h.symbol for h in analyzed] == ["BIG", "MID"]  # cum 0.95
        assert all(h.weight > 0 for h in analyzed)

    def test_unsorted_input_resorted(self):
        holdings = [Holding("C", 0.10), Holding("A", 0.50), Holding("B", 0.30)]
        analyzed, _ = select_analyzed(holdings, {"top_k": 2})
        assert [h.symbol for h in analyzed] == ["A", "B"]
