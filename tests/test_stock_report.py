"""Phase 1 tests (§13.1, §13.7) — per-stock composition.

Two headline guards:

* **Three-way consistency (§13.1):** the report's target/upside/beta/composite
  for symbol X equal the holding-detail payload and the fund-table row for X.
  This holds *by construction* — the analyst view is copied verbatim from the
  same quote, beta reuses the same regression, and the composite reuses the
  same :func:`score_holdings` over the same bundles — and the tests pin it.
* **Identity (§13.7):** logo 404 → base64 monogram (never a broken tag), no
  external URL in the embedded logo, description truncated at a sentence
  boundary, and advice-laden blurbs are dropped rather than quoted.
"""

from __future__ import annotations

import base64

import numpy as np
import pandas as pd

from fund_analyzer import holding_detail as hd
from fund_analyzer import stock_report as sr
from fund_analyzer.core import UpsideQuote, score_holdings
from fund_analyzer.report.narrative import check_compliance

# --- shared fixtures ----------------------------------------------------------

WEIGHTS = {"analyst": 0.4, "insider": 0.15, "institutional": 0.15,
           "fundamentals": 0.2, "momentum": 0.1}

QUOTE = UpsideQuote(
    symbol="NVDA", price=200.0, target=290.0, upside=0.45, n_analysts=42,
    target_stat="median", target_low=240.0, target_high=340.0,
    quote_type="EQUITY", sector="Technology", trailing_pe=55.0, forward_pe=32.5,
    market_cap=3.2e12, dispersion=0.34, flags=["wide-dispersion"],
)

# score_holdings-shaped bundle for the target + a peer set (same shape the fund
# path feeds). Fundamentals present on all so that dimension is *available* and
# the composite genuinely depends on the peer cross-section.
SELF_BUNDLE = {
    "symbol": "NVDA", "weight": 0.076, "upside": 0.45, "price": 200.0,
    "price_avg_200": 170.0,
    "grades": {"strong_buy": 20, "buy": 15, "hold": 5, "sell": 1, "strong_sell": 0},
    "insider": {"buy_volume": 1000.0, "sell_volume": 400.0},
    "institutional": {"investors": 2200, "investors_prev": 2000},
    "fundamentals": {"pe": 55.0, "roe": 0.9, "net_margin": 0.45, "debt_equity": 0.2,
                     "revenue_growth": 0.6, "gross_margin": 0.72},
}
PEER_BUNDLES = [
    {"symbol": "AMD", "weight": 0.0, "upside": 0.20, "price": 150.0, "price_avg_200": 140.0,
     "grades": {"strong_buy": 10, "buy": 12, "hold": 8, "sell": 2, "strong_sell": 1},
     "insider": {"buy_volume": 200.0, "sell_volume": 600.0},
     "institutional": {"investors": 1800, "investors_prev": 1850},
     "fundamentals": {"pe": 40.0, "roe": 0.15, "net_margin": 0.10, "debt_equity": 0.05,
                      "revenue_growth": 0.10, "gross_margin": 0.50}},
    {"symbol": "INTC", "weight": 0.0, "upside": -0.05, "price": 30.0, "price_avg_200": 40.0,
     "grades": {"strong_buy": 2, "buy": 5, "hold": 20, "sell": 8, "strong_sell": 3},
     "insider": {"buy_volume": 50.0, "sell_volume": 50.0},
     "institutional": {"investors": 3000, "investors_prev": 3100},
     "fundamentals": {"pe": 90.0, "roe": 0.03, "net_margin": 0.02, "debt_equity": 0.5,
                      "revenue_growth": -0.10, "gross_margin": 0.40}},
    {"symbol": "AVGO", "weight": 0.0, "upside": 0.12, "price": 900.0, "price_avg_200": 850.0,
     "grades": {"strong_buy": 14, "buy": 10, "hold": 4, "sell": 0, "strong_sell": 0},
     "insider": {"buy_volume": 300.0, "sell_volume": 300.0},
     "institutional": {"investors": 2500, "investors_prev": 2450},
     "fundamentals": {"pe": 35.0, "roe": 0.30, "net_margin": 0.25, "debt_equity": 1.2,
                      "revenue_growth": 0.08, "gross_margin": 0.60}},
    {"symbol": "QCOM", "weight": 0.0, "upside": 0.18, "price": 160.0, "price_avg_200": 150.0,
     "grades": {"strong_buy": 8, "buy": 9, "hold": 10, "sell": 1, "strong_sell": 0},
     "insider": {"buy_volume": 120.0, "sell_volume": 80.0},
     "institutional": {"investors": 2100, "investors_prev": 2000},
     "fundamentals": {"pe": 22.0, "roe": 0.40, "net_margin": 0.22, "debt_equity": 0.8,
                      "revenue_growth": 0.05, "gross_margin": 0.56}},
]
PEER_SYMBOLS = [b["symbol"] for b in PEER_BUNDLES]

IDX = pd.bdate_range("2022-01-01", periods=520)


def _series(seed, drift=0.0005, vol=0.02):
    rng = np.random.RandomState(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, len(IDX))), index=IDX)


SYM_PRICES = _series(1)
BENCH_PRICES = _series(3)
FUND_PRICES = _series(2)

PROFILE = {
    "symbol": "NVDA", "name": "NVIDIA Corporation",
    "description": ("NVIDIA Corporation provides graphics and compute processors. "
                    "The company operates in two segments, Graphics and Compute & "
                    "Networking. It was founded in 1993 and is headquartered in Santa Clara."),
    "logo_url": "https://images.example.com/NVDA.png", "exchange": "NASDAQ",
    "sector": "Technology", "industry": "Semiconductors", "market_cap": 3.2e12,
    "currency": "USD", "country": "US", "website": "https://www.nvidia.com",
    "is_etf": False, "is_fund": False,
}

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 16


def _compose(**over):
    kw = dict(
        symbol="NVDA", quote=QUOTE, weights=WEIGHTS, self_bundle=SELF_BUNDLE,
        peer_bundles=PEER_BUNDLES, peer_symbols=PEER_SYMBOLS, enable_momentum=True,
        profile=PROFILE, logo_bytes=None, symbol_prices=SYM_PRICES,
        benchmark_prices=BENCH_PRICES, benchmark_symbol="SOXX", window="1Y",
        frequency="weekly", as_of="2024-06-30",
    )
    kw.update(over)
    return sr.compose_stock_report(**kw)


# --- §13.1 three-way consistency ---------------------------------------------


def test_analyst_view_verbatim_from_quote():
    """target/upside/dispersion/n_analysts equal the quote (and thus the row)."""
    data = _compose()
    assert data.target == QUOTE.target
    assert data.upside == QUOTE.upside
    assert data.target_low == QUOTE.target_low
    assert data.target_high == QUOTE.target_high
    assert data.target_stat == QUOTE.target_stat
    assert data.n_analysts == QUOTE.n_analysts
    assert data.dispersion == QUOTE.dispersion
    assert data.price == QUOTE.price
    assert data.flags == list(QUOTE.flags)


def test_row_parity_matches_engine_mapping():
    """quote_to_row reproduces the fund-table ext-row fields the report reads."""
    row = sr.quote_to_row(QUOTE, name="NVIDIA Corporation", sector="Technology", weight=0.076)
    for key in ("target", "upside", "target_low", "target_high", "target_stat",
                "n_analysts", "dispersion", "price"):
        assert row[key] == getattr(QUOTE, key)


def test_beta_equals_holding_detail():
    """Beta-to-benchmark equals holding-detail's for the same prices/window."""
    row = sr.quote_to_row(QUOTE, name="NVIDIA Corporation", sector="Technology", weight=0.076)
    detail = hd.compose_holding_detail(
        row, fund_symbol="QQQ", benchmark_symbol="SOXX", window="1Y", frequency="weekly",
        symbol_prices=SYM_PRICES, fund_prices=FUND_PRICES, benchmark_prices=BENCH_PRICES,
        as_of="2024-06-30",
    )
    data = _compose()
    assert detail.beta_to_benchmark is not None
    assert data.beta_to_benchmark == detail.beta_to_benchmark
    assert data.r2_to_benchmark == detail.r2_to_benchmark
    # and the report also carries target/upside identical to the detail payload
    assert data.target == detail.target
    assert data.upside == detail.upside


def test_composite_equals_fund_table_score():
    """Composite/percentile equal score_holdings over the identical bundles."""
    scores, _ = score_holdings([SELF_BUNDLE] + PEER_BUNDLES, WEIGHTS, True)
    fund_score = scores["NVDA"]
    data = _compose()
    assert data.composite == fund_score.composite
    assert data.percentile == fund_score.percentile
    assert data.weights_used == fund_score.weights_used
    # composite is a real number here (all dimensions available), not a rating
    assert data.composite is not None and -1.0 <= data.composite <= 1.0
    assert 0.0 <= data.percentile <= 100.0


def test_components_expose_v3_subscores_with_raw_inputs():
    """Global-eval dimensions ARE the v3 sub-scores, raw inputs visible (§13.2 seed)."""
    data = _compose()
    keys = {c["key"] for c in data.components}
    assert {"analyst", "insider", "institutional", "fundamentals", "momentum"} <= keys
    analyst = next(c for c in data.components if c["key"] == "analyst")
    assert analyst["available"] and "rating_component" in analyst["raw"]


def test_degraded_without_fmp():
    """No FMP → reduced report, Yahoo analyst/price intact, nothing fabricated."""
    data = _compose(profile=None, self_bundle=None, peer_bundles=(), has_fmp=False)
    assert data.degraded is True
    assert data.degraded_reasons
    # analyst view still verbatim from the quote
    assert data.target == QUOTE.target and data.upside == QUOTE.upside
    # composite falls back to the analyst-only dimension (no fabricated peers)
    assert data.peer_set_size == 1
    assert data.name == "NVDA"  # profile absent → symbol stands in, not invented


# --- §13.7 identity -----------------------------------------------------------


def test_logo_404_falls_back_to_base64_monogram():
    uri, is_mono = sr.resolve_logo(None, "NVDA", "NVIDIA Corporation")
    assert is_mono is True
    assert uri.startswith("data:image/svg+xml;base64,")
    # decodes to a real SVG containing the monogram initials
    svg = base64.b64decode(uri.split(",", 1)[1]).decode("utf-8")
    assert svg.startswith("<svg") and ">NV<" in svg


def test_real_logo_embedded_as_base64_not_url():
    uri, is_mono = sr.resolve_logo(PNG_BYTES, "NVDA", "NVIDIA Corporation")
    assert is_mono is False
    assert uri.startswith("data:image/png;base64,")
    juri, _ = sr.resolve_logo(JPEG_BYTES, "NVDA", "NVIDIA")
    assert juri.startswith("data:image/jpeg;base64,")


def test_logo_data_uri_has_no_external_url():
    """Even the monogram SVG's xmlns is hidden inside base64 (§13.7)."""
    for logo in (None, PNG_BYTES):
        data = _compose(logo_bytes=logo)
        assert data.logo_data_uri.startswith("data:")
        assert "http://" not in data.logo_data_uri
        assert "https://" not in data.logo_data_uri


def test_description_truncated_at_sentence_boundary():
    out = sr.truncate_description(PROFILE["description"], max_sentences=2)
    assert out is not None
    assert out.endswith(".")
    assert "founded in 1993" not in out           # 3rd sentence dropped
    assert len(sr.split_sentences(out)) == 2
    # composed report quotes the clean description
    data = _compose()
    assert data.description_is_quoted is True
    assert data.description == out


def test_advice_laden_description_is_not_quoted():
    blurb = "Analysts recommend the stock. It looks like a strong buy right now."
    assert sr.clean_quoted_description(blurb) is None
    data = _compose(profile={**PROFILE, "description": blurb})
    assert data.description is None
    assert data.description_is_quoted is False
    # identity line is still present and clean
    assert data.identity_line
    assert check_compliance(data.identity_line) == []


def test_identity_line_generated_and_compliant():
    data = _compose()
    assert "NVIDIA Corporation" in data.identity_line
    assert "Semiconductors" in data.identity_line
    assert "NASDAQ" in data.identity_line
    assert check_compliance(data.identity_line) == []
    assert check_compliance(data.nominative_note) == []


def test_all_generated_text_is_banned_phrase_clean():
    """Generated text is clean. Fixed caveats/disclaimer boilerplate is exempt
    (it negates advice, e.g. '...not a recommendation'), exactly as the fund
    report exempts its DISCLAIMER constant — those are stripped before the
    full-document check in Phase 6."""
    data = _compose(profile=None, self_bundle=None, peer_bundles=(), has_fmp=False)
    generated = " ".join(filter(None, [
        data.identity_line, data.nominative_note, *(data.degraded_reasons or []),
    ]))
    assert check_compliance(generated) == []
    # the fixed caveats ARE boilerplate: they deliberately contain negated
    # advice words and are handled like DISCLAIMER, not treated as generated text
    assert any("recommendation" in c for c in sr.STOCK_CAVEATS)


# --- fund/ETF redirect --------------------------------------------------------


def test_fund_ticker_flagged_for_redirect():
    etf_quote = UpsideQuote(symbol="SPY", quote_type="ETF")
    data = sr.compose_stock_report(
        symbol="SPY", quote=etf_quote, weights=WEIGHTS,
        profile={"name": "SPDR S&P 500 ETF", "is_etf": True},
    )
    assert data.is_fund is True
    data2 = _compose(profile={**PROFILE, "is_fund": True})
    assert data2.is_fund is True


def test_to_dict_is_serializable_and_complete():
    data = _compose()
    d = data.to_dict()
    for key in ("symbol", "identity_line", "logo_data_uri", "target", "upside",
                "composite", "percentile", "components", "beta_to_benchmark"):
        assert key in d
    # deterministic: composing twice yields an equal payload
    assert sr.compose_stock_report(
        symbol="NVDA", quote=QUOTE, weights=WEIGHTS, self_bundle=SELF_BUNDLE,
        peer_bundles=PEER_BUNDLES, peer_symbols=PEER_SYMBOLS, profile=PROFILE,
        symbol_prices=SYM_PRICES, benchmark_prices=BENCH_PRICES,
        benchmark_symbol="SOXX", as_of="2024-06-30",
    ).to_dict() == d
