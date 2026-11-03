"""Website (fund_analyzer.web) — offline: a fake builder stands in for the CLI."""
import html as _html
import os
import threading
import time

import pytest

os.environ.setdefault("FA_WEB_NO_AUTOCREATE", "1")
from fastapi.testclient import TestClient

from fund_analyzer.report.narrative import check_compliance
from fund_analyzer.report.text import DISCLAIMER
from fund_analyzer.web import pages
from fund_analyzer.web.app import _dress_report, create_app
from fund_analyzer.web.builder import BuildResult
from fund_analyzer.web.service import Limits, ReportService


class FakeBuilder:
    def __init__(self, fail=(), gate: threading.Event | None = None):
        self.calls, self.fail, self.gate = [], set(fail), gate

    def __call__(self, kind, ticker, target, timeout):
        self.calls.append((kind, ticker))
        if self.gate:
            self.gate.wait(5)
        if ticker in self.fail:
            return BuildResult(False, 0.01, "no data")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"<html><head><title>{ticker}</title></head><body><style>h1{{color:red}}</style>"
                          f"<h1>{kind} {ticker} report</h1></body></html>")
        return BuildResult(True, 0.01)


def make(tmp_path, builder=None, **limits):
    svc = ReportService(tmp_path, Limits(**limits), builder=builder or FakeBuilder())
    return svc, TestClient(create_app(svc))


def settle(svc):
    for _ in range(200):
        if not svc._inflight:
            return
        time.sleep(0.01)
    raise AssertionError("build never finished")


def visible(text):
    return check_compliance(text.replace(_html.escape(DISCLAIMER), ""))


# --- pages ------------------------------------------------------------------

def test_home_has_search_and_disclaimer(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/")
    assert r.status_code == 200
    assert 'action="/go"' in r.text and "Not investment advice" in r.text
    assert '/terms' in r.text and '/privacy' in r.text


@pytest.mark.parametrize("path", ["/", "/terms", "/privacy"])
def test_site_chrome_passes_banned_phrase_filter(tmp_path, path):
    _, c = make(tmp_path)
    assert visible(c.get(path).text) == []


def test_generated_pages_pass_banned_phrase_filter():
    for text in (pages.building("fund", "QQQ", 12), pages.not_built("stock", "ZZZZ"),
                 pages.message("Please slow down", "Try again in a minute."), pages.report_bar("fund", "QQQ"),
                 pages.report_head("fund", "QQQ"), pages.report_head("stock", "AAPL")):
        assert visible(text) == []


# --- search → stable URL ----------------------------------------------------

def test_search_redirects_to_canonical_url(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/go", params={"q": " qqq ", "kind": "fund"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/fund/QQQ"
    r = c.get("/go", params={"q": "aapl", "kind": "stock"}, follow_redirects=False)
    assert r.headers["location"] == "/stock/AAPL"


def test_lowercase_url_redirects(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/fund/qqq", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/fund/QQQ"


@pytest.mark.security
@pytest.mark.parametrize("bad", ["QQQ;rm -rf /", "../../etc/passwd", "<script>", "A" * 40, ""])
def test_bad_tickers_rejected_before_any_build(tmp_path, bad):
    b = FakeBuilder()
    _, c = make(tmp_path, b)
    r = c.get("/go", params={"q": bad})
    assert r.status_code == 400
    assert "<script>" not in r.text.split("<footer>")[0].replace('value="&lt;script&gt;"', "")
    assert b.calls == []


# --- build, cache, dedupe ---------------------------------------------------

def test_first_visit_builds_then_serves_report_with_bar(tmp_path):
    b = FakeBuilder()
    svc, c = make(tmp_path, b)
    r = c.get("/fund/QQQ")
    assert r.status_code == 200 and "Building the fund report for QQQ" in r.text
    assert 'http-equiv="refresh"' in r.text
    settle(svc)
    r = c.get("/fund/QQQ")
    assert "fund QQQ report" in r.text
    assert pages.SITE_NAME in r.text                      # injected bar: way home + disclaimer
    assert r.text.index("Not investment advice") < r.text.index("fund QQQ report")
    assert b.calls == [("fund", "QQQ")]


def test_served_report_gets_preview_tags_and_site_css_last(tmp_path):
    svc, c = make(tmp_path)
    c.get("/fund/QQQ"); settle(svc)
    text = c.get("/fund/QQQ").text
    assert 'property="og:title" content="QQQ fund report' in text
    assert text.index("og:title") < text.index("</head>")
    assert text.index("h1{color:red}") < text.index(".fa-bar{") < text.index("</body>")  # wins over report CSS
    assert 'name="kind" value="fund"' in text                       # bar search stays on the same kind


def test_report_css_rules_that_must_not_regress():
    css = pages.REPORT_CSS
    assert "@media screen and (max-width:760px)" in css             # never on paper: print would lose columns
    assert "(max-width:760px)" not in css.replace("@media screen and (max-width:760px)", "")
    assert "position:sticky" not in css.split("@media")[0]          # a sticky bar hides report headers and anchors
    assert ":not(.group)" in css                                    # group headers are wider than a phone
    assert " inherit;" not in css.replace("font-family:inherit;", "")  # inherit isn't valid inside a shorthand


@pytest.mark.parametrize("filler", ["", "Türkiye İş Bankası " * 12])
def test_dress_report_places_everything_correctly_with_unicode(filler):
    # "İ".lower() is two characters, which must not shift the insertion points.
    raw = f"<html><head><title>x</title></head><body class='a'><p>{filler}</p></body></html>"
    out = _dress_report(raw, "fund", "QQQ")
    assert out.endswith("</style></body></html>")
    assert "<body class='a'><header" in out and "<head><meta" in out


def test_dress_report_survives_fragments():
    assert "fa-bar" in _dress_report("<p>no document tags</p>", "stock", "AAPL")


def test_failed_search_keeps_what_the_visitor_typed(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/go", params={"q": "bad;x", "kind": "stock"})
    assert r.status_code == 400 and 'value="bad;x"' in r.text
    assert 'value="stock" checked' in r.text


def test_cached_report_is_not_rebuilt(tmp_path):
    b = FakeBuilder()
    svc, c = make(tmp_path, b)
    c.get("/stock/AAPL"); settle(svc)
    for _ in range(5):
        assert "stock AAPL report" in c.get("/stock/AAPL").text
    assert b.calls == [("stock", "AAPL")]


def test_concurrent_requests_share_one_build(tmp_path):
    gate = threading.Event()
    b = FakeBuilder(gate=gate)
    svc, c = make(tmp_path, b)
    for _ in range(6):
        assert "Building" in c.get("/fund/SPY").text
    gate.set(); settle(svc)
    assert b.calls == [("fund", "SPY")]


def test_failed_build_shows_honest_page_and_is_not_retried_immediately(tmp_path):
    b = FakeBuilder(fail={"ZZZZ"})
    svc, c = make(tmp_path, b)
    c.get("/fund/ZZZZ"); settle(svc)
    r = c.get("/fund/ZZZZ")
    assert r.status_code == 404 and "No report for ZZZZ" in r.text
    assert "no data" not in r.text                        # internal detail stays in logs
    c.get("/fund/ZZZZ")
    assert b.calls == [("fund", "ZZZZ")]


# --- abuse limits -----------------------------------------------------------

def test_per_visitor_hourly_limit(tmp_path):
    svc, c = make(tmp_path, builds_per_ip_per_hour=2)
    for t in ("AAA", "BBB"):
        c.get(f"/fund/{t}"); settle(svc)
    r = c.get("/fund/CCC")
    assert r.status_code == 429 and "Retry-After" in r.headers
    assert "fund AAA report" in c.get("/fund/AAA").text  # cached reports still served


def test_daily_cap(tmp_path):
    svc, c = make(tmp_path, daily_build_cap=1, builds_per_ip_per_hour=99)
    c.get("/fund/AAA"); settle(svc)
    r = c.get("/fund/BBB")
    assert r.status_code == 429 and "limit for new reports" in r.text


def test_builder_crash_does_not_wedge_the_ticker(tmp_path):
    def boom(*a):
        raise RuntimeError("kaboom")
    svc, c = make(tmp_path, boom)
    c.get("/fund/QQQ"); settle(svc)
    assert c.get("/fund/QQQ").status_code == 404


# --- ops & hardening --------------------------------------------------------

def test_healthz_is_cheap(tmp_path):
    b = FakeBuilder()
    _, c = make(tmp_path, b)
    assert c.get("/healthz").json() == {"ok": True} and b.calls == []


@pytest.mark.security
def test_ops_stats_hidden_without_token(tmp_path, monkeypatch):
    _, c = make(tmp_path)
    monkeypatch.delenv("OPS_TOKEN", raising=False)
    assert c.get("/ops/stats").status_code == 404
    monkeypatch.setenv("OPS_TOKEN", "s3cret-test-value")
    assert c.get("/ops/stats", params={"token": "wrong"}).status_code == 404
    r = c.get("/ops/stats", headers={"X-Ops-Token": "s3cret-test-value"})
    assert r.status_code == 200 and "builds_started" in r.json()


@pytest.mark.security
def test_security_headers_and_no_api_docs(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(p).status_code == 404


def test_404_is_a_clean_page(tmp_path):
    _, c = make(tmp_path)
    r = c.get("/nope")
    assert r.status_code == 404 and "Page not found" in r.text and "Traceback" not in r.text


def test_robots_blocks_search_endpoint(tmp_path):
    _, c = make(tmp_path)
    assert "Disallow: /go" in c.get("/robots.txt").text
