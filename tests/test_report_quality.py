"""§3 report-quality tests — collapse, formatting, charts, pagination.

Covers the presentation contract the stock report is held to:

* §3.1 collapse logic at the data-ratio boundary, zero-data omission, and a
  parser assertion that a degraded report contains no n/a-majority grid.
* §3.2 all number rendering goes through ``fund_analyzer.format`` — proved by
  grepping the builder, not by trusting it.
* §3.3 every figure carries a title and a subtitle naming its source (and its
  window where it has one), all drawn from the one chartstyle module.
* §2.2/§2.7 the page-1 hierarchy and the confidence line.
* §3.6 PDF pagination spot-assertions over the battery (skipped when the
  WeasyPrint native chain is unavailable).
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from fund_analyzer import format as fmt
from fund_analyzer import stock_engine as eng
from fund_analyzer.config import Config
from fund_analyzer.core import UpsideQuote
from fund_analyzer.providers import news as news_mod
from fund_analyzer.report import chartstyle as cs
from fund_analyzer.report import collapse
from fund_analyzer.report import stock_builder as sb

NOW = "2026-07-24T12:00:00+00:00"


# --- battery fixtures ---------------------------------------------------------


def _series(seed, periods=1600, end="2026-06-30", end_at=None):
    idx = pd.bdate_range(end=end, periods=periods)
    r = np.random.RandomState(seed)
    s = pd.Series(100 * np.cumprod(1 + r.normal(0.0004, 0.02, len(idx))), index=idx)
    return s * (end_at / float(s.iloc[-1])) if end_at else s


class Market:
    """Distinct seed per symbol — a collision would fake a beta of exactly 1.00."""

    call_count = 0
    SEEDS = {"SPY": 2, "ACWI": 12, "XLK": 3, "XLI": 13, "XLY": 14,
             "AAPL": 21, "MSFT": 22, "GOOGL": 23, "CRAI": 41, "ICFI": 42}

    def __init__(self, periods=1600, subject=None, price=None):
        self.periods, self.subject, self.price = periods, subject, price

    def get_price_history(self, sym):
        seed = self.SEEDS.get(sym, 7)
        n = 1600 if sym in ("SPY", "ACWI", "XLK", "XLI", "XLY") else self.periods
        end_at = self.price if (self.subject and sym == self.subject) else None
        return {"total_return": _series(seed, n, end_at=end_at), "as_of": "2026-06-30"}

    def get_fund_meta(self, sym):
        return {"category": "Technology"}


class QP:
    def __init__(self, **kw):
        self.kw = kw

    def get_quote(self, sym):
        return UpsideQuote(symbol=sym, **self.kw)


class NoFMP:
    def available(self):
        return False


class FMP:
    """Rich provider (mega-cap) with per-symbol overrides for the thin profile."""

    def __init__(self, rich=True):
        self.rich = rich

    def available(self):
        return True

    def get_profile(self, s):
        if self.rich:
            return {"symbol": s, "name": "Apple Inc.", "description": "Apple Inc. makes devices.",
                    "logo_url": None, "exchange": "NASDAQ", "sector": "Technology",
                    "industry": "Consumer Electronics", "market_cap": 3.28e12,
                    "currency": "USD", "country": "US", "beta": 1.24, "avg_volume": 5.4e7,
                    "shares_outstanding": 1.5e10, "is_etf": False, "is_fund": False}
        return {"symbol": s, "name": "CRA International, Inc.", "description": None,
                "logo_url": None, "exchange": "NASDAQ", "sector": "Industrials",
                "industry": "Consulting Services", "market_cap": 1.18e9, "currency": "USD",
                "country": "US", "beta": None, "avg_volume": 6.1e4,
                "shares_outstanding": 6.8e6, "is_etf": False, "is_fund": False}

    def get_logo_bytes(self, s, url=None):
        return None

    def get_peers(self, s):
        return ["MSFT", "GOOGL"] if self.rich else ["ICFI"]

    def get_earnings(self, s):
        if not self.rich:
            return None
        return {"history": [{"date": "2025-09-27", "revenue": 4.1e11, "eps": 7.24}],
                "surprises": [{"date": "2026-05-01", "actual": 1.65, "estimated": 1.61}],
                "next_date": "2026-07-30"}

    def get_key_metrics(self, s):
        if not self.rich:
            return {"net_margin": 0.058, "as_of": "2026-03-31"}
        return {"enterprise_value": 3.35e12, "pe": 34.2, "pb": 51.2, "ps": 8.6, "ev_ebitda": 25.4,
                "gross_margin": 0.462, "operating_margin": 0.315, "net_margin": 0.247, "roe": 1.47,
                "roa": 0.29, "debt_equity": 1.87, "current_ratio": 0.87, "fcf_yield": 0.034,
                "dividend_yield": 0.0044, "payout_ratio": 0.152, "revenue_growth": 0.061,
                "eps_growth": 0.098, "as_of": "2026-03-29"}

    def get_dividends(self, s):
        return {"ex_date": "2026-05-11", "history": [{"date": "2026-05-11", "dividend": 0.25}]} \
            if self.rich else None

    _RICH = {"AAPL": {"pe": 34.2, "roe": 1.47, "net_margin": 0.247, "forward_pe": 29.8,
                      "revenue_growth": 0.061, "pb": 51.2, "ev_ebitda": 25.4},
             "MSFT": {"pe": 36.1, "roe": 0.37, "net_margin": 0.36, "forward_pe": 31.0,
                      "revenue_growth": 0.15, "pb": 11.4, "ev_ebitda": 23.1},
             "GOOGL": {"pe": 26.4, "roe": 0.31, "net_margin": 0.28, "forward_pe": 22.5,
                       "revenue_growth": 0.14, "pb": 7.1, "ev_ebitda": 17.2}}

    def get_fundamentals(self, s):
        if self.rich:
            return dict(self._RICH.get(s, {}))
        return {"net_margin": 0.058} if s == "CRAI" else {"net_margin": 0.049}

    def get_analyst_grades(self, s):
        return {"strong_buy": 18, "buy": 12, "hold": 9, "sell": 2, "strong_sell": 0} \
            if self.rich else None

    def get_insider_stats(self, s, months=6):
        return {"buy_volume": 2.4e6, "sell_volume": 8.1e6, "buy_count": 3, "sell_count": 11} \
            if self.rich else None

    def get_institutional(self, s):
        return {"investors": 6420, "investors_prev": 6180} if self.rich else None

    def get_quote(self, s):
        return {"price": 214.29, "price_avg_200": 198.4} if self.rich else None


def _no_news(symbol, *, enabled=True, now=None):
    """Fixture news provider with no items — keeps these tests focused."""
    return news_mod.NewsBlock(False, [], None, NOW, news_mod.UNAVAILABLE_NOTE, 30,
                              enabled=enabled)


def build(profile="mega", config=None, news_provider=_no_news):
    if profile == "mega":
        return eng.build_stock_report(
            "AAPL", config=config or Config(), market=Market(1600, "AAPL", 214.29),
            quote_provider=QP(price=214.29, target=245.50, n_analysts=41, target_stat="median",
                              target_low=175.0, target_high=300.0, quote_type="EQUITY",
                              sector="Technology", trailing_pe=34.2, forward_pe=29.8,
                              market_cap=3.28e12, dispersion=0.256, currency="USD"),
            fmp_client=FMP(True), now=NOW, save_snapshot=False, news_provider=news_provider)
    if profile == "thin":
        return eng.build_stock_report(
            "CRAI", config=config or Config(), market=Market(260, "CRAI", 173.44),
            quote_provider=QP(price=173.44, target=205.0, n_analysts=2, target_stat="mean",
                              target_low=195.0, target_high=215.0, quote_type="EQUITY",
                              sector="Industrials", market_cap=1.18e9, currency="USD"),
            fmp_client=FMP(False), now=NOW, save_snapshot=False, news_provider=news_provider)
    return eng.build_stock_report(                                    # degraded
        "AAPL", config=config or Config(), market=Market(1600, "AAPL", 214.29),
        quote_provider=QP(price=214.29, target=245.50, n_analysts=41, target_stat="median",
                          quote_type="EQUITY", sector="Technology", market_cap=3.28e12),
        fmp_client=NoFMP(), now=NOW, save_snapshot=False, news_provider=news_provider)


@pytest.fixture(scope="module")
def mega():
    return build("mega")


@pytest.fixture(scope="module")
def thin():
    return build("thin")


@pytest.fixture(scope="module")
def degraded():
    return build("degraded")


# --- helpers ------------------------------------------------------------------

_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def table_data_ratios(html: str) -> list[float]:
    """Fraction of populated cells for every rendered table."""
    out = []
    for body in _TABLE_RE.findall(html):
        cells = [_TAG_RE.sub("", c).strip() for c in _CELL_RE.findall(body)]
        if not cells:
            continue
        na = sum(1 for c in cells if c in ("n/a", "—", "-", ""))
        out.append(1 - na / len(cells))
    return out


# --- §3.1 collapse logic ------------------------------------------------------


class TestCollapseVerdicts:
    def test_boundary_just_under_collapses_just_over_renders(self):
        # 10 cells, threshold 0.4: 3 present → collapse, 4 present → render.
        under = [1.0, 2.0, 3.0] + [None] * 7
        over = [1.0, 2.0, 3.0, 4.0] + [None] * 6
        assert collapse.assess(under, min_ratio=0.4).collapsed
        assert collapse.assess(over, min_ratio=0.4).render

    def test_zero_data_is_omitted_not_collapsed(self):
        v = collapse.assess([None] * 8, min_ratio=0.4)
        assert v.omitted and not v.collapsed
        assert v.counts_phrase == "0 of 8"

    def test_empty_block_is_omitted_without_dividing_by_zero(self):
        assert collapse.assess([], min_ratio=0.4).omitted

    def test_ratio_is_clamped_so_bad_config_cannot_hide_everything(self):
        # Clamped to 1.0: a partly-populated block collapses, a full one still renders.
        assert collapse.assess([1, 2, None], min_ratio=9.9).collapsed
        assert collapse.assess([1, 2, 3], min_ratio=9.9).render
        # Clamped to 0.0: nothing collapses, but an empty block is still omitted.
        assert collapse.assess([1, None, None], min_ratio=-5).render
        assert collapse.assess([None, None], min_ratio=-5).omitted

    def test_present_count_accepts_values_or_rendered_strings(self):
        assert collapse.present_count([1.0, None, float("nan"), True]) == 1
        assert collapse.present_count(["29.8×", "n/a", "—", "", " "]) == 1

    def test_threshold_comes_from_config(self):
        assert collapse.min_data_ratio(Config()) == pytest.approx(0.4)
        assert collapse.min_data_ratio(Config(section_min_data_ratio=0.75)) == pytest.approx(0.75)


class TestCollapseInRenderedReport:
    def test_thin_report_collapses_the_key_figures_grid(self, thin):
        html = sb.render_stock_html(thin)
        assert "Fundamentals are largely undisclosed" in html
        assert "figgrid" not in html.split("<h2>Fundamentals")[1].split("<h3>")[0]
        # the collapse still DELIVERS the figures that exist
        assert "Net margin 5.8%" in html and "Market cap $1.18B" in html

    def test_thin_report_collapses_the_peer_grid(self, thin):
        html = sb.render_stock_html(thin)
        assert "Only 1 peer with comparable data" in html
        assert "<table class='peers" not in html

    def test_rich_report_still_renders_the_grids(self, mega):
        html = sb.render_stock_html(mega)
        assert "figgrid" in html and "<table class='peers" in html
        assert "Fundamentals are largely undisclosed" not in html

    def test_no_na_majority_table_survives_in_any_profile(self, mega, thin, degraded):
        for rep in (mega, thin, degraded):
            for ratio in table_data_ratios(sb.render_stock_html(rep)):
                assert ratio >= 0.4, f"an n/a-wall table survived (data ratio {ratio:.2f})"

    def test_degraded_report_has_no_empty_framed_block(self, degraded):
        html = sb.render_stock_html(degraded)
        # no relationship card whose whole body is a dash
        assert "<div class='relcard'><h4>Sector ETF</h4>" not in html
        # no dimension row printing "n/a" as if it were prose
        assert "insider n/a" not in html and "vs n/a med" not in html
        assert ">n/a n/a<" not in html.replace(" ", " ")

    def test_unmeasurable_checklist_row_has_no_broken_comparator(self, thin, degraded):
        for rep in (thin, degraded):
            html = sb.render_stock_html(rep)
            assert "&gt; n/a" not in html and "> n/a" not in sb.visible_text(html)
            assert "no threshold available" in html

    def test_peer_median_over_zero_observations_is_not_a_cell(self, mega, thin):
        for rep in (mega, thin):
            assert "(n=0)" not in sb.render_stock_html(rep)

    def test_config_threshold_changes_the_outcome(self):
        # At 0.9 even the rich profile's key figures collapse; the report dict
        # carries the threshold so the rendering is reproducible from it alone.
        rep = build("mega", config=Config(section_min_data_ratio=0.99))
        assert rep["min_data_ratio"] == pytest.approx(0.99)
        assert "Fundamentals are largely undisclosed" in sb.render_stock_html(rep)


# --- §3.2 formatting ----------------------------------------------------------


class TestFormattingConsolidated:
    #: A numeric format spec inside an f-string replacement field — `{x:.1f}`,
    #: `{x:+.2f}`, `{x:,.0f}`. Anchored on `{`…`}` and only applied to lines
    #: that actually contain an f-string, so the embedded CSS (which is a plain
    #: triple-quoted string full of things like `max-width:100%`) is not
    #: mistaken for Python formatting.
    FSTRING = re.compile(r"""f["']""")
    SPEC = re.compile(r"\{[^{}]*:[+,]?[0-9]*\.[0-9]+[fd%][^{}]*\}")

    def test_builder_contains_no_ad_hoc_number_formatting(self):
        import inspect

        source = inspect.getsource(sb)
        offenders = []
        for lineno, line in enumerate(source.splitlines(), 1):
            if self.FSTRING.search(line) and self.SPEC.search(line):
                offenders.append((lineno, line.strip()))
        # _css_len is the one sanctioned exception: CSS geometry (a bar width, a
        # bar height), not a figure a reader interprets. Everything a reader
        # reads as a number must route through format.py.
        allowed = [o for o in offenders if "{value:" in o[1]]
        assert offenders == allowed, (
            "ad-hoc number formatting left in the report builder: "
            + "; ".join(f"line {n}: {t}" for n, t in offenders if (n, t) not in allowed))

    def test_the_grep_would_actually_catch_a_regression(self):
        """The §3.2 guard is only worth having if it fails on a real offender."""
        bad = '''x = f"{value * 100.0:.1f}%"'''
        assert self.FSTRING.search(bad) and self.SPEC.search(bad)
        css = "img.chart{max-height:66mm;width:auto;max-width:100%}"
        assert not self.FSTRING.search(css)

    def test_section_modules_delegate_to_format(self):
        from fund_analyzer import stock_checklist as sc
        from fund_analyzer import stock_eval as se
        from fund_analyzer import stock_sections as ss

        # The copies that had drifted are now the same objects...
        assert ss._pct is fmt.pct and se._pct is fmt.pct and sc._pct is fmt.pct
        assert ss._money is fmt.money and se._money is fmt.money
        assert ss._mult is fmt.mult and se._num is fmt.num
        # ...and the renderer keeps no private formatter at all: it calls the
        # format module by name, so there is nothing left that can drift.
        import inspect

        for private in ("_pct", "_num", "_mult", "_money", "_price"):
            assert not hasattr(sb, private), f"stock_builder re-defined {private}"
        assert "fmt." in inspect.getsource(sb)

    def test_money_no_longer_disagrees_across_modules(self):
        from fund_analyzer import stock_checklist as sc
        from fund_analyzer import stock_eval as se
        from fund_analyzer import stock_sections as ss

        rendered = {ss._money(3.28e12), se._money(3.28e12), fmt.money(3.28e12)}
        assert rendered == {"$3.28T"}
        assert sc._money(210.0) == "$210.00"       # the checklist renders prices

    def test_conventions(self):
        assert fmt.pct(0.042, signed=True) == "+4.2%"
        assert fmt.pct(-0.018, signed=True) == "−1.8%"      # typographic minus
        assert fmt.price(96.09) == "$96.09" and fmt.price(151.2) == "$151.20"
        assert fmt.price(1234.5) == "$1,234.50"             # thousands separator
        assert fmt.money(3.28e12) == "$3.28T" and fmt.money(1234) == "$1,234"
        # The sign sits OUTSIDE the currency symbol: "$-5.70M" reads as a typo.
        assert fmt.money(-5.7e6) == "−$5.70M" and fmt.price(-12.5) == "−$12.50"
        assert fmt.mult(29.8) == "29.8×" and fmt.num(1.87) == "1.87"
        assert fmt.count(61000) == "61.0K" and fmt.count(6.8e6) == "6.80M"
        assert fmt.score(0.45) == "+0.45" and fmt.score(-0.13) == "−0.13"
        assert fmt.ordinal(1) == "1st" and fmt.ordinal(42) == "42nd" and fmt.ordinal(13) == "13th"

    def test_missing_is_na_never_zero(self):
        for fn in (fmt.pct, fmt.num, fmt.mult, fmt.money, fmt.price, fmt.count, fmt.score):
            assert fn(None) == fmt.NA
            assert fn(float("nan")) == fmt.NA
            assert fn("not a number") == fmt.NA
            assert fn(True) == fmt.NA          # a bool is not a measurement

    def test_prices_align_on_the_decimal_point(self, mega):
        """The old renderer emitted '$96.09' beside '$151' in one row."""
        html = sb.render_stock_html(mega)
        row = re.search(r"<div class='w52row'>.*?</div>", html, re.S)
        prices = re.findall(r"\$[\d,]+(?:\.\d+)?", row.group(0))
        assert prices and all("." in p for p in prices), prices

    def test_one_minus_glyph_in_rendered_numbers(self, mega):
        text = sb.visible_text(sb.render_stock_html(mega))
        # No ASCII hyphen immediately preceding a digit anywhere in the prose.
        assert not re.search(r"(?<![\w–—])-\d", text), \
            re.findall(r".{18}(?<![\w–—])-\d.{6}", text)[:5]


# --- §3.3 charts --------------------------------------------------------------


class TestChartStyle:
    def test_every_figure_carries_a_title_and_a_sourced_subtitle(self, monkeypatch):
        from fund_analyzer.report import charts as ch

        seen = []
        real = cs.finish

        def spy(figure, axes, title, *, note="", source=cs.SOURCE_PRICES,
                window=None, as_of=None, dpi=cs.DEFAULT_DPI):
            seen.append((title, cs.subtitle_text(note, source=source, window=window,
                                                 as_of=as_of)))
            return real(figure, axes, title, note=note, source=source, window=window,
                        as_of=as_of, dpi=dpi)

        monkeypatch.setattr(cs, "finish", spy)
        prices = _series(1)
        bench = _series(2)
        ch.chart_rebased_performance("AAPL", prices, {"SPY": bench}, window="1Y", dpi=60)
        ch.chart_drawdown("AAPL", prices, window="5Y", dpi=60)
        ch.chart_excess_return("AAPL", prices, "SPY", bench, window="1Y", dpi=60)
        ch.placeholder("Nothing here", "no data", dpi=60)

        assert seen, "no figure was finished"
        for title, subtitle in seen:
            assert title.strip(), "a figure was rendered without a title"
            assert "Source:" in subtitle, f"{title!r} has no source in its subtitle"
        windowed = [s for t, s in seen if "—" in t and ("1Y" in t or "5Y" in t)]
        assert windowed and all("Window:" in s for s in windowed)

    def test_styles_come_from_the_one_module(self):
        from fund_analyzer.report import charts as ch

        # charts re-exports chartstyle's palette rather than defining its own.
        assert ch.FUND_COLOR is cs.FUND_COLOR and ch.BENCH_COLORS is cs.BENCH_COLORS
        assert ch.series_color is cs.series_color and ch.placeholder is cs.placeholder
        for name in ("FUND_COLOR", "POSITIVE", "NEGATIVE", "NEUTRAL", "GRID", "INK"):
            assert getattr(cs, name) in cs.PALETTE

    def test_subject_series_keeps_its_colour_and_others_are_distinct(self):
        cs.reset_palette()
        assert cs.series_color("AAPL", "AAPL") == cs.FUND_COLOR
        picked = {cs.series_color(s, "AAPL") for s in ("SPY", "XLK", "ACWI")}
        assert cs.FUND_COLOR not in picked and len(picked) == 3

    def test_no_font_is_below_the_legible_floor(self):
        for name in ("FONT_TITLE", "FONT_SUBTITLE", "FONT_AXIS_LABEL", "FONT_TICK",
                     "FONT_LEGEND", "FONT_ANNOTATION"):
            assert getattr(cs, name) >= cs.MIN_LEGIBLE_FONT, name

    def test_subtitle_composition(self):
        s = cs.subtitle_text("a note", source="X", window="1Y", as_of="2026-06-30")
        assert s == "a note · Source: X · Window: 1Y · as of 2026-06-30"
        assert cs.subtitle_text("", source="X") == "Source: X"


# --- Yahoo-only provider: available, but no FMP endpoints --------------------


class _YahooLikeSignals:
    """Reproduces the field bug: available() is True and get_fundamentals works,
    but there is NO get_profile/get_peers/get_earnings — exactly the Yahoo
    signals provider that made the report render as an unexplained empty shell."""

    def available(self):
        return True

    def get_fundamentals(self, s):
        return {"pe": 40.3, "roe": 1.5, "net_margin": 0.25, "forward_pe": 34.5}


class _MetaMarket(Market):
    """Market whose get_fund_meta carries the Yahoo identity fields (name,
    sector, industry, description) the provider now surfaces from ticker.info."""

    def get_fund_meta(self, sym):
        return {"symbol": sym, "name": "Apple Inc.", "sector": "Technology",
                "industry": "Consumer Electronics", "exchange": "NasdaqGS",
                "country": "United States", "website": "https://www.apple.com",
                "description": "Apple Inc. designs and markets consumer electronics.",
                "market_cap": 3.28e12, "currency": "USD", "beta": 1.1,
                "avg_volume": 5.4e7, "shares_outstanding": 1.5e10, "category": None}


def _build_yahoo_only(news_provider=_no_news):
    return eng.build_stock_report(
        "AAPL", config=Config(), market=_MetaMarket(1600, "AAPL", 214.29),
        quote_provider=QP(price=214.29, target=245.50, n_analysts=41, target_stat="median",
                          quote_type="EQUITY", sector="Technology", trailing_pe=40.3,
                          forward_pe=34.5, market_cap=3.28e12, currency="USD"),
        fmp_client=_YahooLikeSignals(), now=NOW, save_snapshot=False,
        news_provider=news_provider)


class TestYahooOnlyProviderIsNotEmpty:
    """Regression: a Yahoo-only run must render a real identity and say WHY the
    FMP-only sections are absent — it used to do neither."""

    def test_identity_is_populated_from_yahoo_meta(self):
        rep = _build_yahoo_only()
        html = sb.render_stock_html(rep)
        d = rep["data"]
        assert d["name"] == "Apple Inc."           # not the bare ticker
        assert d["sector"] == "Technology" and d["industry"] == "Consumer Electronics"
        assert d["description"]                      # business summary carried through
        assert "<h1>AAPL</h1>" not in html          # no name-less header
        assert "Apple Inc." in html

    def test_it_flags_degraded_and_explains_the_missing_sections(self):
        rep = _build_yahoo_only()
        assert rep["degraded"] is True
        reason = " ".join(rep["degraded_reasons"])
        assert "FMP" in reason
        for missing in ("peer", "earnings", "ownership"):
            assert missing in reason.lower()

    def test_yahoo_fundamentals_still_populate(self):
        rep = _build_yahoo_only()
        figs = rep["key_figures"]["figures"]
        present = sum(1 for f in figs if f["value"] is not None)
        assert present >= 4          # market cap, PEs, beta, shares, margins, roe…
        assert "12 of 23" not in rep["data_quality"]["line"] or present >= 4
        assert "key figures" in rep["data_quality"]["line"]

    def test_the_confidence_line_names_the_provider_gap(self):
        rep = _build_yahoo_only()
        assert "no company-data provider (FMP)" in rep["data_quality"]["line"]


# --- §2.2 / §2.7 page-1 hierarchy --------------------------------------------


class TestPageOneHierarchy:
    def _above_analysis(self, rep):
        html = sb.render_stock_html(rep)
        return sb.visible_text(html[:html.find("<h2>Global evaluation")])

    def test_price_day_move_target_and_changes_are_on_page_one(self, mega):
        head = self._above_analysis(mega)
        assert "$214.29" in head                       # price
        assert "day move" in head                      # day move
        assert "$245.50" in head and "41 analysts" in head   # analyst view
        assert "Since the last report" in head         # what changed
        assert "Confidence" in head                    # §2.7

    def test_day_move_is_derived_and_dated(self, mega):
        d = mega["data"]
        assert d["last_close"] is not None and d["previous_close"] is not None
        assert d["day_change_pct"] == pytest.approx(
            d["last_close"] / d["previous_close"] - 1.0)
        assert d["day_move_as_of"] == "2026-06-30"

    def test_day_move_is_none_not_zero_without_history(self):
        from fund_analyzer.stock_report import day_move

        assert day_move(None)["day_change_pct"] is None
        assert day_move(pd.Series([1.0]))["day_change_pct"] is None

    def test_disclaimer_no_longer_precedes_the_facts(self, mega):
        html = sb.render_stock_html(mega)
        assert html.index("class='snapshot'") < html.index("class='disclaimer'")

    def test_confidence_line_states_facts_and_flags_thin_coverage(self, mega, thin):
        assert "41 analysts" in mega["data_quality"]["line"]
        assert mega["data_quality"]["facts"][0]["ok"] is True
        thin_dq = thin["data_quality"]
        assert "2 analysts" in thin_dq["line"] and "1 sector peer" in thin_dq["line"]
        assert thin_dq["all_ok"] is False
        assert "confidence-warn" in sb.render_stock_html(thin)

    def test_confidence_line_reports_the_real_peer_count(self, mega):
        assert "2 sector peers" in mega["data_quality"]["line"]

    def test_degraded_identity_does_not_repeat_the_ticker(self, degraded):
        html = sb.render_stock_html(degraded)
        assert "<h1>AAPL</h1>" in html
        assert "AAPL (AAPL) operates" not in sb.visible_text(html)

    def test_degraded_mode_states_its_reduced_basis(self, degraded):
        line = degraded["data_quality"]["line"]
        # A reduced run names what FMP would have added, and still reports the
        # key figures Yahoo does supply rather than a blanket "no data".
        assert "no company-data provider (FMP)" in line
        assert "key figures" in line


# --- §2.8 tone ----------------------------------------------------------------


class TestTone:
    def test_no_snake_case_metric_keys_reach_the_page(self, mega, thin, degraded):
        for rep in (mega, thin, degraded):
            text = sb.visible_text(sb.render_stock_html(rep))
            leaked = re.findall(r"\b[a-z]+_[a-z_]+\b", text)
            assert not leaked, f"raw field names in rendered prose: {sorted(set(leaked))}"

    def test_sub_scores_are_labelled_as_sub_scores(self, mega):
        text = sb.visible_text(sb.render_stock_html(mega))
        if "insider" in text:
            assert "insider sub-score" in text

    def test_no_plural_disagreement_on_a_count_of_one(self, thin):
        text = sb.visible_text(sb.render_stock_html(thin))
        assert not re.search(r"\b1 (sector peers|analysts|changes)\b", text)

    def test_glossary_only_defines_terms_the_report_uses(self, thin):
        """A thin report used to define ROE/Debt-equity while rendering both n/a."""
        text = sb.visible_text(sb.render_stock_html(thin))
        terms = {e["term"] for e in thin["glossary"]}
        for absent in ("Return on equity", "Debt / equity", "Revenue growth"):
            if absent in terms:
                assert f"{absent} n/a" not in text, f"{absent} defined but shown as n/a"


# --- §3.6 PDF pagination ------------------------------------------------------

from fund_analyzer.report.pdf import render_pdf, weasyprint_status  # noqa: E402

_WEASY_OK = weasyprint_status()[0]
pdfonly = pytest.mark.skipif(
    not _WEASY_OK, reason="WeasyPrint native chain unavailable (GTK/Pango/Cairo)")

_HEADINGS = ("Global evaluation", "Key points", "Checklist", "Comparison &amp; sector",
             "Five-year history", "Fundamentals &amp; key figures",
             "Provenance &amp; methodology", "Glossary")


def _pdf_pages(rep, tmp_path, name):
    from pypdf import PdfReader

    out = tmp_path / f"{name}.pdf"
    result = render_pdf(sb.render_stock_html(rep), str(out), "weasyprint")
    assert result.ok, result.reason
    reader = PdfReader(str(out))
    pages = []
    for page in reader.pages:
        text = re.sub(r"\s+", " ", page.extract_text() or "").strip()
        data = page.get_contents().get_data()
        names = set(re.findall(rb"/(\w+)\s+Do\b", data))
        xobj = page.get("/Resources", {}).get("/XObject", {})
        figures = sum(
            1 for n in names
            if (xobj.get("/" + n.decode("latin1")) or {})
            and xobj["/" + n.decode("latin1")].get_object().get("/Subtype") == "/Image")
        pages.append({"text": text, "figures": figures})
    return pages


@pdfonly
class TestPdfPagination:
    def test_every_page_is_numbered_and_carries_the_running_header(self, mega, tmp_path):
        pages = _pdf_pages(mega, tmp_path, "mega")
        total = len(pages)
        for i, page in enumerate(pages, 1):
            assert f"Page {i} of {total}" in page["text"], f"page {i} has no page number"
            assert "stock report" in page["text"], f"page {i} has no running header"

    def test_no_heading_is_stranded_at_the_foot_of_a_page(self, mega, thin, degraded, tmp_path):
        from html import unescape

        for name, rep in (("mega", mega), ("thin", thin), ("degraded", degraded)):
            for i, page in enumerate(_pdf_pages(rep, tmp_path, name), 1):
                body = re.sub(r"\s*\S.*?— stock report Page \d+ of \d+$", "",
                              page["text"]).strip()
                for heading in _HEADINGS:
                    assert not body.endswith(unescape(heading)), \
                        f"{name} page {i} ends on the heading {heading!r}"

    def test_no_half_empty_page(self, mega, thin, degraded, tmp_path):
        """A page may be text-light only when figures are filling it."""
        for name, rep in (("mega", mega), ("thin", thin), ("degraded", degraded)):
            pages = _pdf_pages(rep, tmp_path, name)
            for i, page in enumerate(pages[:-1], 1):     # the last page may be short
                assert len(page["text"]) >= 700 or page["figures"] > 0, \
                    f"{name} page {i} is half empty ({len(page['text'])} chars, no figure)"

    def test_report_stays_compact(self, mega, tmp_path):
        assert len(_pdf_pages(mega, tmp_path, "mega")) <= 10
