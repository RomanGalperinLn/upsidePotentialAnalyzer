"""PDF export tests (offline). The WeasyPrint native-render path skips when
its GTK/Pango/Cairo libs are unavailable — the real packaging proof is the
clean-Windows CI job, not this suite."""

from __future__ import annotations

import pytest

from fund_analyzer.report import pdf as pdfmod
from fund_analyzer.report.pdf import (
    PDF_ENGINES,
    PdfError,
    PdfResult,
    assert_offline,
    render_pdf,
    render_pdf_with_fallback,
    weasyprint_status,
)

WEASY_OK = weasyprint_status()[0]
weasy_required = pytest.mark.skipif(
    not WEASY_OK, reason=f"WeasyPrint native libs unavailable: {weasyprint_status()[1]}"
)

# A guaranteed-valid PNG, generated rather than hand-typed (a corrupt base64
# would make WeasyPrint's Pillow decode choke — a real report never hits this
# since its chart PNGs come straight from matplotlib's savefig).
def _valid_png_b64() -> str:
    import base64
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (4, 4), (31, 78, 121, 255)).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


_PNG_1x1 = _valid_png_b64()
SMALL_HTML = (
    "<!DOCTYPE html><html><head><style>@media print { "
    "table { break-inside: avoid; } thead { display: table-header-group; } }"
    "</style></head><body><h1>Test</h1>"
    f"<img src='data:image/png;base64,{_PNG_1x1}'>"
    "<table><thead><tr><th>A</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>"
    "</body></html>"
)


class TestAssertOffline:
    def test_rejects_http(self):
        with pytest.raises(PdfError, match="external URL"):
            assert_offline('<img src="http://evil/x.png">')
        with pytest.raises(PdfError):
            assert_offline('<a href="https://example.com">x</a>')

    def test_allows_data_uris_and_anchors(self):
        assert_offline('<img src="data:image/png;base64,AAAA"><a href="#risk">Risk</a>')
        assert_offline(SMALL_HTML)  # no exception


class TestAvailabilityAndDispatch:
    def test_status_is_tuple(self):
        ok, reason = weasyprint_status()
        assert isinstance(ok, bool)
        assert ok or reason  # a reason string when unavailable

    def test_unknown_engine_raises(self):
        with pytest.raises(PdfError, match="unknown PDF engine"):
            render_pdf(SMALL_HTML, "/tmp/x.pdf", engine="nope")

    def test_offline_check_runs_before_render(self, tmp_path):
        with pytest.raises(PdfError, match="external URL"):
            render_pdf('<img src="http://x/y">', str(tmp_path / "x.pdf"))


class TestBrowserFallback:
    def test_browser_engine_writes_html(self, tmp_path):
        out = tmp_path / "report.pdf"
        result = render_pdf(SMALL_HTML, str(out), engine="browser")
        assert result.ok and result.engine == "browser"
        assert result.html_path.endswith(".html")
        assert (tmp_path / "report.html").read_text().startswith("<!DOCTYPE")
        assert "Print" in result.reason  # instruction present

    def test_weasyprint_unavailable_degrades_to_browser(self, tmp_path, monkeypatch):
        # Force WeasyPrint "unavailable" regardless of the local machine.
        monkeypatch.setattr(pdfmod, "_WEASY_STATUS", (False, "forced unavailable for test"))
        result = render_pdf_with_fallback(SMALL_HTML, str(tmp_path / "r.pdf"), "weasyprint")
        assert result.ok is True
        assert result.engine == "browser"
        assert result.html_path and result.path is None
        assert "forced unavailable" in result.reason  # original cause carried

    def test_fallback_never_raises_on_renderer_miss(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pdfmod, "_WEASY_STATUS", (False, "x"))
        # Must not raise even though weasyprint can't render.
        render_pdf_with_fallback(SMALL_HTML, str(tmp_path / "r.pdf"), "weasyprint")


class TestPlaywrightSeam:
    def test_playwright_absent_degrades_not_crashes(self, tmp_path):
        # Playwright is intentionally not a dependency.
        result = render_pdf(SMALL_HTML, str(tmp_path / "r.pdf"), engine="playwright")
        if not result.ok:  # the expected path in this repo
            assert result.fallback == "browser"
            assert "not installed" in result.reason or "Playwright" in result.reason


class TestWeasyPrintRender:
    @weasy_required
    def test_renders_valid_pdf(self, tmp_path):
        out = tmp_path / "r.pdf"
        result = render_pdf(SMALL_HTML, str(out), engine="weasyprint")
        assert result.ok and result.path == str(out)
        data = out.read_bytes()
        assert data[:5] == b"%PDF-"  # magic bytes
        assert len(data) > 500

    @weasy_required
    def test_report_html_to_pdf_has_sections(self, tmp_path):
        # Build a small real report HTML and render it.
        from tests.test_report_builder import _bundle
        from fund_analyzer.report import builder

        html = builder.render_html(builder.compute_report(_bundle()))
        out = tmp_path / "report.pdf"
        result = render_pdf(html, str(out), engine="weasyprint")
        assert result.ok
        assert out.read_bytes()[:5] == b"%PDF-"

    @weasy_required
    def test_determinism_modulo_timestamp(self, tmp_path, monkeypatch):
        # WeasyPrint honours SOURCE_DATE_EPOCH for reproducible PDF metadata.
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        render_pdf(SMALL_HTML, str(a), "weasyprint")
        render_pdf(SMALL_HTML, str(b), "weasyprint")
        assert a.read_bytes() == b.read_bytes()


class TestEngineWrapper:
    def test_write_report_pdf_uses_config_and_guards_bad_engine(self, tmp_path, monkeypatch):
        import fund_analyzer.engine as engine_mod
        from fund_analyzer.config import Config

        monkeypatch.setattr(engine_mod, "_config", Config(pdf_engine="garbage"))
        monkeypatch.setattr(pdfmod, "_WEASY_STATUS", (False, "x"))
        # Malformed engine → default (weasyprint) → unavailable → browser.
        result = engine_mod.write_report_pdf(SMALL_HTML, str(tmp_path / "r.pdf"))
        assert result.ok and result.engine == "browser"
        monkeypatch.setattr(engine_mod, "_config", None)


class TestCliFormats:
    def _outcome(self):
        from tests.test_report_builder import _bundle
        from fund_analyzer.report import builder

        html = builder.render_html(builder.compute_report(_bundle()))
        return {"available": True, "html": html, "data": {"analysis": {"rows_ext": []}},
                "calls": 3, "fund": "TEST"}

    @pytest.fixture
    def patched(self, monkeypatch):
        import fund_analyzer.engine as engine_mod

        monkeypatch.setattr(engine_mod, "generate_report", lambda *a, **k: self._outcome())
        return engine_mod

    def test_format_html_default(self, patched, tmp_path, capsys):
        import fund_analyzer.__main__ as cli

        out = tmp_path / "r.html"
        assert cli.main(["report", "TEST", "--out", str(out)]) == 0
        assert out.exists() and out.read_text().startswith("<!DOCTYPE")

    def test_format_pdf_browser_engine(self, patched, tmp_path, capsys):
        import fund_analyzer.__main__ as cli

        out = tmp_path / "r.pdf"
        rc = cli.main(["report", "TEST", "--format", "pdf", "--pdf-engine", "browser",
                       "--out", str(out)])
        assert rc == 0
        # Browser engine writes the sibling HTML for manual print.
        assert (tmp_path / "r.html").exists()
        assert "HTML written" in capsys.readouterr().out

    def test_format_both(self, patched, tmp_path, monkeypatch):
        import fund_analyzer.__main__ as cli

        monkeypatch.setattr(pdfmod, "_WEASY_STATUS", (False, "x"))
        out = tmp_path / "r.html"
        assert cli.main(["report", "TEST", "--format", "both", "--out", str(out)]) == 0
        assert (tmp_path / "r.html").exists()  # HTML written for both

    @weasy_required
    def test_format_pdf_weasyprint(self, patched, tmp_path):
        import fund_analyzer.__main__ as cli

        out = tmp_path / "r.pdf"
        assert cli.main(["report", "TEST", "--format", "pdf", "--out", str(out)]) == 0
        assert out.exists() and out.read_bytes()[:5] == b"%PDF-"


def test_all_engines_registered():
    assert set(PDF_ENGINES) == {"weasyprint", "browser", "playwright"}


def test_pdf_result_to_dict():
    r = PdfResult(True, "weasyprint", path="/x.pdf")
    d = r.to_dict()
    assert d["ok"] and d["engine"] == "weasyprint" and d["path"] == "/x.pdf"
