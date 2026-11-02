"""§3.4–§3.6 — Recent headlines, self-containment, and news determinism.

The feature's whole surface is: a verbatim headline, its publisher, its
timestamp and a link. These tests hold that line from both directions — that
the selection pipeline behaves (dedupe / window / cap / ordering / degradation)
and that nothing more than those four fields can reach the page.

The self-containment tests are the careful ones (§B3). The report bans external
*loaded* resources absolutely, and permits external *navigational* anchors only
inside the news block; both directions are asserted, because a check that only
tests one of them would pass a report that had quietly gone online.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest

from fund_analyzer.providers import news as nw
from fund_analyzer.report import news_block as nb
from fund_analyzer.report import stock_builder as sb
from fund_analyzer.report.pdf import (PdfError, assert_offline, offline_violations,
                                      render_pdf, weasyprint_status)

NOW = dt.datetime(2026, 7, 24, 12, 0, tzinfo=dt.timezone.utc)

RAW = [
    {"title": "Apple beats quarterly revenue estimates on services strength",
     "site": "Reuters", "url": "https://www.reuters.com/technology/apple-q3-2026",
     "publishedDate": "2026-07-23 21:05:00",
     "text": "FULL ARTICLE BODY THAT MUST NEVER BE REPRODUCED. " * 12},
    {"title": "Apple beats quarterly revenue estimates on services strength!",
     "site": "Yahoo Finance", "url": "https://finance.yahoo.com/news/apple-q3",
     "publishedDate": "2026-07-23 21:40:00"},              # near-identical title
    {"title": "Apple beats quarterly revenue estimates on services strength",
     "site": "Reuters", "url": "https://www.reuters.com/technology/apple-q3-2026?utm=x",
     "publishedDate": "2026-07-23 22:00:00"},              # same URL + tracking param
    {"title": "Regulators open review of App Store billing terms",
     "site": "Bloomberg", "url": "https://www.bloomberg.com/news/app-store-eu",
     "publishedDate": "2026-07-22 08:15:00"},
    {"title": "Supplier signals stronger orders for the autumn cycle",
     "site": "Nikkei Asia", "url": "https://asia.nikkei.com/supplier-orders",
     "publishedDate": "2026-07-19 02:30:00"},
    {"title": "Stale story from well outside the window",
     "site": "Archive Wire", "url": "https://example.com/archive/old",
     "publishedDate": "2026-01-04 12:00:00"},
    {"title": "No link, so it cannot be attributed", "site": "Nowhere", "url": "",
     "publishedDate": "2026-07-21 10:00:00"},
]


def _select(raw=RAW, count=8, window_days=30):
    return nw.select(raw, "fmp", now=NOW, window_days=window_days, count=count)


# --- §3.4 selection pipeline --------------------------------------------------


class TestSelection:
    def test_dedupes_by_url_ignoring_tracking_params(self):
        urls = [i.url for i in _select()]
        assert len({u.split("?")[0] for u in urls}) == len(urls)
        assert sum("reuters.com/technology/apple-q3-2026" in u for u in urls) == 1

    def test_dedupes_near_identical_titles_across_publishers(self):
        titles = [i.title for i in _select()]
        assert sum("Apple beats quarterly revenue" in t for t in titles) == 1

    def test_window_filter_drops_older_items(self):
        assert not any("Stale story" in i.title for i in _select())
        # widen the window and it comes back — the filter, not the parser, dropped it
        assert any("Stale story" in i.title for i in _select(window_days=365))

    def test_undated_items_are_kept_and_sort_last(self):
        raw = list(RAW) + [{"title": "Undated wire item", "site": "Wire",
                            "url": "https://example.org/undated"}]
        items = nw.select(raw, "fmp", now=NOW, window_days=30, count=8)
        assert items[-1].title == "Undated wire item"

    def test_ordering_is_newest_first(self):
        stamps = [nw.parse_timestamp(i.published) for i in _select() if i.published]
        assert stamps == sorted(stamps, reverse=True)

    def test_cap_is_respected(self):
        assert len(_select(count=2)) == 2
        assert len(_select(count=0)) == 0

    def test_items_without_a_link_are_dropped(self):
        assert not any("cannot be attributed" in i.title for i in _select())

    def test_only_four_fields_survive_and_no_body_text(self):
        item = next(i for i in _select() if "Reuters" in i.publisher)
        assert set(item.to_dict()) == {"title", "publisher", "url", "published"}
        for value in item.to_dict().values():
            assert "FULL ARTICLE BODY" not in str(value)
        # every stored string stays within headline length (§3.4 length bounds)
        for i in _select():
            assert len(i.title) <= nw.MAX_HEADLINE_CHARS

    def test_oversized_title_is_dropped_not_truncated(self):
        """Truncating would break the 'verbatim' guarantee, so we drop instead."""
        raw = [{"title": "x" * (nw.MAX_HEADLINE_CHARS + 1), "site": "S",
                "url": "https://e.com/a", "publishedDate": "2026-07-23 10:00:00"}]
        assert nw.select(raw, "fmp", now=NOW, window_days=30, count=8) == []

    def test_body_fields_are_never_read(self):
        for field in nw._BODY_FIELDS:
            raw = [{"title": "A headline", "site": "S", "url": "https://e.com/a",
                    "publishedDate": "2026-07-23 10:00:00", field: "SECRET PROSE"}]
            items = nw.normalize(raw, "fmp")
            assert items and "SECRET PROSE" not in str(items[0].to_dict())

    @pytest.mark.parametrize("raw,expected", [
        (1753300000, "2025-07-23"),                      # yfinance epoch seconds
        ("2026-07-23 21:05:00", "2026-07-23"),
        ("2026-07-23T21:05:00Z", "2026-07-23"), ("2026-07-23", "2026-07-23"),
    ])
    def test_timestamp_parsing(self, raw, expected):
        assert nw.parse_timestamp(raw).isoformat().startswith(expected)

    def test_unparseable_timestamp_is_none_not_now(self):
        assert nw.parse_timestamp("not a date") is None
        assert nw.parse_timestamp(None) is None

    def test_yfinance_nested_payload_shape(self):
        raw = [{"id": "x", "content": {
            "title": "Nested payload headline",
            "pubDate": "2026-07-22T09:00:00Z",
            "provider": {"displayName": "Yahoo Finance"},
            "canonicalUrl": {"url": "https://finance.yahoo.com/news/nested"},
            "summary": "SHOULD NOT APPEAR"}}]
        items = nw.normalize(raw, "yahoo")
        assert len(items) == 1
        assert items[0].publisher == "Yahoo Finance"
        assert items[0].url.endswith("/nested")
        assert "SHOULD NOT APPEAR" not in str(items[0].to_dict())


# --- §B7 degradation ladder ---------------------------------------------------


class _Fmp:
    def __init__(self, rows):
        self.rows = rows

    def available(self):
        return True

    def get_stock_news(self, symbol, limit):
        return self.rows


class _DeadFmp(_Fmp):
    def get_stock_news(self, symbol, limit):
        raise RuntimeError("provider exploded")


def _yahoo_factory(rows):
    class T:
        def __init__(self, sym):
            self.news = rows
    return T


class TestDegradationLadder:
    def test_fmp_is_preferred(self):
        block = nw.fetch_news("AAPL", fmp_client=_Fmp(RAW), now=NOW)
        assert block.available and block.source == nw.SOURCE_FMP

    def test_falls_back_to_yahoo_when_fmp_is_empty(self):
        block = nw.fetch_news("AAPL", fmp_client=_Fmp([]),
                              yahoo_factory=_yahoo_factory(RAW), now=NOW)
        assert block.available and block.source == nw.SOURCE_YAHOO

    def test_falls_back_when_fmp_raises(self):
        block = nw.fetch_news("AAPL", fmp_client=_DeadFmp([]),
                              yahoo_factory=_yahoo_factory(RAW), now=NOW)
        assert block.available and block.source == nw.SOURCE_YAHOO

    def test_unavailable_when_neither_provider_returns(self):
        block = nw.fetch_news("AAPL", fmp_client=_Fmp([]),
                              yahoo_factory=_yahoo_factory([]), now=NOW)
        assert not block.available and block.items == []
        assert block.source is None and block.note == nw.UNAVAILABLE_NOTE

    def test_no_provider_at_all_degrades_quietly(self):
        block = nw.fetch_news("AAPL", yahoo_factory=_yahoo_factory(None), now=NOW)
        assert not block.available and block.note == nw.UNAVAILABLE_NOTE

    def test_disabled_by_config_builds_nothing(self):
        block = nw.fetch_news("AAPL", fmp_client=_Fmp(RAW), enabled=False, now=NOW)
        assert not block.enabled and block.items == []
        assert nb.render_news(block.to_dict()) == []

    def test_empty_window_says_so_rather_than_looking_broken(self):
        old = [dict(RAW[5])]
        block = nw.fetch_news("AAPL", fmp_client=_Fmp(old), now=NOW, window_days=30)
        assert not block.available and "last 30 days" in block.note


class TestCache:
    class _Cache:
        def __init__(self):
            self.store = {}
            self.reads = 0

        def get(self, key, ttl):
            self.reads += 1
            return self.store.get(key)

        def set(self, key, value):
            self.store[key] = value

    def test_second_fetch_is_served_from_cache(self):
        cache = self._Cache()
        calls = {"n": 0}

        class Counting(_Fmp):
            def get_stock_news(self, symbol, limit):
                calls["n"] += 1
                return RAW

        first = nw.fetch_news("AAPL", fmp_client=Counting(RAW), cache=cache, now=NOW)
        second = nw.fetch_news("AAPL", fmp_client=Counting(RAW), cache=cache, now=NOW)
        assert calls["n"] == 1
        assert [i.to_dict() for i in first.items] == [i.to_dict() for i in second.items]

    def test_a_broken_cache_never_breaks_the_fetch(self):
        class Broken:
            def get(self, key, ttl):
                raise RuntimeError("cache down")

            def set(self, key, value):
                raise RuntimeError("cache down")

        block = nw.fetch_news("AAPL", fmp_client=_Fmp(RAW), cache=Broken(), now=NOW)
        assert block.available


# --- rendering ----------------------------------------------------------------


def _rendered(items_source=RAW, **kw):
    block = nw.fetch_news("AAPL", fmp_client=_Fmp(items_source), now=NOW, **kw)
    return "".join(nb.render_news(block.to_dict())), block


class TestRendering:
    def test_headline_attribution_and_link_only(self):
        html, block = _rendered()
        for item in block.items:
            assert item.title in html or item.title.replace("'", "&#x27;") in html
            assert item.publisher in html
            assert f"href='{item.url}'" in html
        assert "FULL ARTICLE BODY" not in html

    def test_every_link_carries_noopener_noreferrer_and_the_news_class(self):
        html, _ = _rendered()
        anchors = re.findall(r"<a\b[^>]*>", html)
        assert anchors
        for a in anchors:
            assert 'rel="noopener noreferrer"' in a
            assert nb.NEWS_LINK_CLASS in a

    def test_fetch_timestamp_is_rendered(self):
        html, _ = _rendered()
        assert "Fetched 2026-07-24 12:00 UTC" in html

    def test_heading_names_the_content_as_third_party(self):
        html, _ = _rendered()
        assert nb.HEADING in html and "third-party" in nb.HEADING

    def test_empty_state_still_renders_a_heading_and_one_line(self):
        html, block = _rendered([])
        assert nb.HEADING in html and not block.available
        assert "thin-note" in html and "newslist" not in html

    def test_no_interpretation_words_are_added(self):
        """§B4 — the app contributes labels and timestamps, nothing evaluative."""
        html, _ = _rendered()
        app_text = sb.visible_text(html)
        for item in nw.fetch_news("AAPL", fmp_client=_Fmp(RAW), now=NOW).items:
            app_text = app_text.replace(item.title, " ").replace(item.publisher, " ")
        for banned in ("sentiment", "bullish", "bearish", "positive news",
                       "negative news", "score", "signal", "because", "driven by"):
            assert banned not in app_text.lower(), banned


# --- §3.5 self-containment, both directions -----------------------------------

NEWS_HTML = (
    "<section class='news'><h2>Recent headlines (third-party)</h2>"
    "<a class='news-link' href='https://example.com/a' rel=\"noopener noreferrer\">Head</a>"
    "</section>")


class TestSelfContainmentSplit:
    def test_no_external_loaded_resource_is_ever_allowed(self):
        for bad in ('<img src="http://evil/x.png">',
                    '<script src="https://cdn/x.js"></script>',
                    '<link rel="stylesheet" href="https://cdn/x.css">'):
            assert offline_violations(bad), bad
            with pytest.raises(PdfError, match="external URL"):
                assert_offline(bad)

    def test_loaded_resource_is_rejected_even_inside_the_news_block(self):
        sneaky = NEWS_HTML.replace("<h2>", '<img src="https://evil/track.gif"><h2>')
        problems = offline_violations(sneaky)
        assert any("loaded resource" in p for p in problems)

    def test_external_url_in_css_is_rejected(self):
        html = "<style>body{background:url(https://cdn/bg.png)}</style>"
        assert any("style" in p for p in offline_violations(html))

    def test_news_anchor_is_permitted(self):
        assert offline_violations(NEWS_HTML) == []
        assert_offline(NEWS_HTML)

    def test_the_same_anchor_outside_the_news_block_is_rejected(self):
        outside = NEWS_HTML.replace("class='news'", "class='comparison'")
        problems = offline_violations(outside)
        assert problems and "outside the news block" in problems[0]

    def test_news_anchor_without_rel_is_rejected(self):
        no_rel = NEWS_HTML.replace(' rel="noopener noreferrer"', "")
        assert any("noopener" in p for p in offline_violations(no_rel))

    def test_news_anchor_without_the_marker_class_is_rejected(self):
        no_class = NEWS_HTML.replace("class='news-link' ", "")
        assert any(nb.NEWS_LINK_CLASS in p for p in offline_violations(no_class))

    def test_data_uris_and_internal_anchors_stay_fine(self):
        assert offline_violations(
            '<img src="data:image/png;base64,AAAA"><a href="#risk">Risk</a>') == []


# --- integration: the report as a whole ---------------------------------------

from tests.test_report_quality import build  # noqa: E402


def _news_provider(symbol, *, enabled=True, now=None):
    """Fixture provider (§B5) — fixed items, so the report stays reproducible."""
    stamp = now or NOW
    if not enabled:
        return nw.NewsBlock(False, [], None, stamp.isoformat(), nw.DISABLED_NOTE, 30,
                            enabled=False)
    items = nw.select(RAW, "fmp", now=NOW, window_days=30, count=8)
    return nw.NewsBlock(True, items, "fmp", stamp.isoformat(), "", 30)


@pytest.fixture(scope="module")
def with_news():
    return build("mega", news_provider=_news_provider)


class TestReportIntegration:
    def test_report_carries_the_news_block(self, with_news):
        html = sb.render_stock_html(with_news)
        assert "<section class='news'>" in html
        assert "Apple beats quarterly revenue" in html

    def test_whole_report_passes_the_split_offline_gate(self, with_news):
        html = sb.render_stock_html(with_news)
        assert offline_violations(html) == []
        assert_offline(html)

    def test_every_external_url_in_the_report_lives_in_the_news_block(self, with_news):
        html = sb.render_stock_html(with_news)
        news = re.search(r"<section class='news'>.*?</section>", html, re.S).group(0)
        assert html.count("https://") == news.count("https://") > 0

    def test_methodology_note_documents_the_non_determinism(self, with_news):
        html = sb.render_stock_html(with_news)
        assert nb.NEWS_METHODOLOGY in sb.visible_text(html)

    def test_news_off_removes_the_section_entirely(self):
        def off(symbol, *, enabled=True, now=None):
            return nw.NewsBlock(False, [], None, NOW.isoformat(), nw.DISABLED_NOTE, 30,
                                enabled=False)

        html = sb.render_stock_html(build("mega", news_provider=off))
        assert "<section class='news'>" not in html
        assert "https://" not in html          # and the report is fully offline again

    def test_determinism_with_the_fixture_provider(self):
        """§B5 — byte-equality modulo the fetch timestamp."""
        a = sb.render_stock_html(build("mega", news_provider=_news_provider))
        b = sb.render_stock_html(build("mega", news_provider=_news_provider))
        assert a == b

    def test_report_prose_around_the_headlines_is_banned_phrase_clean(self, with_news):
        html = sb.render_stock_html(with_news)
        # Strip the third-party titles: the gate applies to APP-generated text.
        for item in with_news["news"]["items"]:
            html = html.replace(item["title"], " ")
        assert sb.compliance_scan(html) == []


@pytest.mark.skipif(not weasyprint_status()[0],
                    reason="WeasyPrint native chain unavailable")
class TestPdfLinks:
    def test_links_survive_into_the_pdf(self, with_news, tmp_path):
        from pypdf import PdfReader

        out = tmp_path / "news.pdf"
        result = render_pdf(sb.render_stock_html(with_news), str(out), "weasyprint")
        assert result.ok, result.reason
        uris = []
        for page in PdfReader(str(out)).pages:
            for annot in (page.get("/Annots") or []):
                uri = (annot.get_object().get("/A") or {}).get("/URI")
                if uri:
                    uris.append(str(uri))
        expected = {i["url"] for i in with_news["news"]["items"]}
        assert expected and expected.issubset(set(uris)), (expected, uris)
