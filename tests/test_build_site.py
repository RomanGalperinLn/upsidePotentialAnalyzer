"""Static-site home page (tools/build_site.py) — offline, no report generation."""
import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "build_site", Path(__file__).resolve().parent.parent / "tools" / "build_site.py")
build_site = importlib.util.module_from_spec(_spec)
sys.modules["build_site"] = build_site          # dataclasses resolve their module by name
_spec.loader.exec_module(build_site)

from fund_analyzer.report.narrative import check_compliance
from fund_analyzer.report.text import DISCLAIMER

WHEN = dt.datetime(2026, 11, 2, 11, 0, tzinfo=dt.timezone.utc)
R = build_site.PageResult


def _page(results):
    return build_site.render_index(results, WHEN)


def test_ok_pages_link_and_failures_say_unavailable():
    page = _page([R("fund", "QQQ", True, 1.0), R("stock", "AAPL", False, 1.0, "boom")])
    assert 'href="fund/QQQ.html"' in page
    assert 'stock/AAPL.html' not in page          # no dead link to a page that wasn't built
    assert "Unavailable in this update" in page
    assert "boom" not in page                     # internal error text never shown to visitors


def test_disclaimers_and_timestamp_present():
    page = _page([R("fund", "QQQ", True, 1.0)])
    assert "Not investment advice" in page
    assert "not investment advice" in page        # the reports' own DISCLAIMER
    assert "2026-11-02 11:00 UTC" in page


def test_home_page_passes_banned_phrase_filter_outside_fixed_disclaimer():
    import html
    page = _page([R("fund", "QQQ", True, 1.0), R("stock", "NVDA", False, 1.0)])
    assert check_compliance(page.replace(html.escape(DISCLAIMER), "")) == []


def test_ticker_text_is_escaped():
    page = _page([R("fund", "<b>", True, 1.0)])
    assert "<b><b>" not in page and "&lt;b&gt;" in page


@pytest.mark.security
def test_ticker_list_goes_through_allowlist(tmp_path):
    bad = tmp_path / "t.json"
    bad.write_text('{"funds": ["QQQ; rm -rf /"], "stocks": []}')
    with pytest.raises(ValueError):
        build_site.load_tickers(bad)


def test_shipped_ticker_list_is_valid():
    cfg = build_site.load_tickers(Path(build_site.ROOT) / "site" / "tickers.json")
    assert cfg["funds"] and cfg["stocks"]
