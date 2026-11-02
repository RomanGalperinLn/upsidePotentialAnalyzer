"""PDF export of the research report — one HTML, several renderers.

The report has exactly one layout: the self-contained HTML the v4 builder
produces, with its ``@media print`` stylesheet (page breaks, repeating table
headers, page numbers). This module turns THAT html into a PDF; it never
authors a second layout.

Renderers, in order of preference:

* **weasyprint** (default) — pure offline HTML→PDF that honours the print
  CSS. Its one liability is a native-library chain (GTK/Pango/Cairo/
  Fontconfig): the Python package imports fine but ``write_pdf`` raises
  ``OSError`` when those libs are absent — which is the norm on a clean
  machine. :func:`weasyprint_status` probes an actual trivial render, so a
  missing-libs box is reported as unavailable rather than crashing mid-report.
* **browser** — the guaranteed fallback: write the HTML and tell the user to
  open it and Save-as-PDF (Ctrl/Cmd-P). No native deps, works everywhere.
* **playwright** — optional, opt-in, NOT bundled (a headless Chromium is
  ~150 MB and fights the single-exe goal). Only used when the user installed
  it themselves and selected it.

Every path is offline: :func:`assert_offline` rejects HTML that references any
``http(s)`` resource before rendering.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

PDF_ENGINES = ("weasyprint", "browser", "playwright")
DEFAULT_ENGINE = "weasyprint"

#: Cached weasyprint probe result — the trivial render is worth doing once.
_WEASY_STATUS: tuple[bool, str] | None = None

_EXTERNAL_URL_RE = re.compile(r"https?://", re.IGNORECASE)

# --- the two kinds of external reference (§B3) --------------------------------
#
# A *loaded resource* — <img src>, <script src>, <link href>, a CSS url() — is
# fetched while the document renders. One of those makes the PDF depend on the
# network and can hang the renderer, so the count allowed anywhere is zero.
#
# A *navigational anchor* — <a href> — is fetched only if a reader clicks it.
# The Recent-headlines block needs them: a headline attributed to a publisher
# with no way to reach the article is a citation to nowhere. They are permitted
# **only** inside that block, only with rel="noopener noreferrer", and the check
# below enforces both directions — no loaded resources anywhere, and no external
# anchor outside the news block.

_NEWS_SECTION_RE = re.compile(
    r"<section[^>]*\bclass=['\"][^'\"]*\bnews\b[^'\"]*['\"][^>]*>.*?</section>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[a-zA-Z][^>]*>")
_STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>.*?</style>", re.IGNORECASE | re.DOTALL)
_ANCHOR_OPEN_RE = re.compile(r"<a(?![a-zA-Z])", re.IGNORECASE)
NEWS_LINK_CLASS = "news-link"
_REQUIRED_REL = ("noopener", "noreferrer")


def _news_spans(html: str) -> list[tuple[int, int]]:
    return [m.span() for m in _NEWS_SECTION_RE.finditer(html)]


def _inside(position: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in spans)


def offline_violations(html: str) -> list[str]:
    """Every external reference this document is not allowed to carry (§B3).

    Returns human-readable strings, empty when the document is clean. Split out
    from :func:`assert_offline` so tests can assert on the *classification*, not
    just on whether an exception fired.
    """
    problems: list[str] = []
    news = _news_spans(html)

    for match in _TAG_RE.finditer(html):
        tag = match.group(0)
        if not _EXTERNAL_URL_RE.search(tag):
            continue
        if _ANCHOR_OPEN_RE.match(tag):
            if not _inside(match.start(), news):
                problems.append(
                    f"external URL in a link outside the news block: {tag[:90]}")
                continue
            rel = tag.lower()
            if NEWS_LINK_CLASS not in rel:
                problems.append(
                    f"external URL in a news link missing the {NEWS_LINK_CLASS} "
                    f"class: {tag[:90]}")
            if not all(token in rel for token in _REQUIRED_REL):
                problems.append(
                    f'external URL in a news link missing rel="noopener '
                    f'noreferrer": {tag[:90]}')
        else:
            problems.append(
                f"external URL in a loaded resource: {tag[:90]}")

    for match in _STYLE_BLOCK_RE.finditer(html):
        if _EXTERNAL_URL_RE.search(match.group(0)):
            problems.append("external URL inside a <style> block (CSS is always loaded)")

    # Bare text occurrences outside any tag: not loadable, but they mean an
    # unescaped URL leaked into prose, which the offline promise should catch.
    # News sections are removed wholesale first — a headline is free to mention
    # a URL in its own text.
    outside = _NEWS_SECTION_RE.sub(" ", html)
    outside = _TAG_RE.sub(" ", _STYLE_BLOCK_RE.sub(" ", outside))
    if _EXTERNAL_URL_RE.search(outside):
        problems.append("external URL in document text outside the news block")

    return problems


class PdfError(Exception):
    """Raised for an unrecoverable PDF-generation problem (caller degrades)."""


@dataclass
class PdfResult:
    """Outcome of a PDF export attempt."""

    ok: bool
    engine: str
    path: str | None = None          # the written .pdf on success
    html_path: str | None = None     # the written .html for the browser path
    reason: str | None = None        # human message when ok is False
    fallback: str | None = None      # suggested next path, e.g. "browser"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "engine": self.engine, "path": self.path,
            "html_path": self.html_path, "reason": self.reason, "fallback": self.fallback,
        }


# --- offline guarantee --------------------------------------------------------


def assert_offline(html: str) -> None:
    """Raise :class:`PdfError` unless the HTML is self-contained (§B3).

    Self-contained means **nothing is loaded from the network while rendering**:
    no external ``img``/``script``/``link`` source, no CSS ``url()``. Base64
    ``data:`` URIs and ``#`` anchors are fine.

    The one permitted external reference is a *navigational* ``<a href>`` inside
    the Recent-headlines block, carrying ``rel="noopener noreferrer"`` — clicking
    it needs the network, rendering it does not, so the PDF still prints
    identically offline. An external link anywhere else is still rejected.
    """
    problems = offline_violations(html)
    if problems:
        raise PdfError(
            "report HTML is not self-contained — "
            + "; ".join(problems[:3])
            + (f" (+{len(problems) - 3} more)" if len(problems) > 3 else "")
            + "; refusing to render a non-self-contained PDF"
        )


# --- weasyprint ---------------------------------------------------------------


def weasyprint_status(force: bool = False) -> tuple[bool, str]:
    """Return ``(available, reason)`` for WeasyPrint, probing a real render.

    Importing the package is not enough — the native GTK/Pango/Cairo chain
    only fails when something is actually rendered. So we render a trivial
    document once and cache the result. ``force`` re-probes (used by tests).
    """
    global _WEASY_STATUS
    if _WEASY_STATUS is not None and not force:
        return _WEASY_STATUS
    native_hint = (
        "On Windows install the GTK runtime; on macOS `brew install pango`; "
        "on Linux the libpango/cairo packages. Falling back to browser print."
    )
    try:
        import weasyprint  # noqa: F401
    except ModuleNotFoundError as exc:
        _WEASY_STATUS = (False, f"WeasyPrint is not installed ({exc}).")
        return _WEASY_STATUS
    except Exception as exc:  # noqa: BLE001
        # WeasyPrint loads its native GTK/Pango/Cairo bindings AT IMPORT, so a
        # missing-libs box raises here (typically OSError) even though the
        # Python package is installed.
        _WEASY_STATUS = (
            False,
            "WeasyPrint is installed but its native libraries (GTK/Pango/Cairo) "
            f"could not be loaded: {exc}. {native_hint}",
        )
        return _WEASY_STATUS
    try:
        weasyprint.HTML(string="<p>probe</p>").write_pdf()
        _WEASY_STATUS = (True, "")
    except Exception as exc:  # noqa: BLE001 — native-library failure at render
        _WEASY_STATUS = (
            False,
            "WeasyPrint is installed but its native libraries (GTK/Pango/Cairo) "
            f"could not be loaded ({type(exc).__name__}). {native_hint}",
        )
    return _WEASY_STATUS


def _render_weasyprint(html: str, out_path: str) -> PdfResult:
    ok, reason = weasyprint_status()
    if not ok:
        return PdfResult(False, "weasyprint", reason=reason, fallback="browser")
    import weasyprint

    try:
        weasyprint.HTML(string=html).write_pdf(out_path)
    except Exception as exc:  # noqa: BLE001 — degrade, never crash the export
        log.warning("WeasyPrint render failed", exc_info=True)
        return PdfResult(
            False, "weasyprint",
            reason=f"WeasyPrint failed while rendering ({exc}).", fallback="browser",
        )
    return PdfResult(True, "weasyprint", path=out_path)


# --- browser fallback ---------------------------------------------------------

BROWSER_INSTRUCTION = (
    "Open this HTML file in your browser and choose Print → Save as PDF "
    "(Ctrl/Cmd-P). The report's print stylesheet handles page breaks and "
    "repeating headers."
)


def _render_browser(html: str, out_path: str) -> PdfResult:
    """Write the HTML (so it can be browser-printed) and return an instruction.

    ``out_path`` is a ``.pdf`` path; we write the sibling ``.html`` and report
    it, since a browser — not this process — produces the actual PDF.
    """
    html_path = out_path[:-4] + ".html" if out_path.lower().endswith(".pdf") else out_path + ".html"
    try:
        with open(html_path, "w", encoding="utf-8") as handle:
            handle.write(html)
    except OSError as exc:
        return PdfResult(False, "browser", reason=f"could not write HTML: {exc}")
    return PdfResult(
        True, "browser", html_path=html_path,
        reason=BROWSER_INSTRUCTION,
    )


# --- playwright (opt-in, not bundled) ----------------------------------------


def _render_playwright(html: str, out_path: str) -> PdfResult:
    """Headless-Chromium render — only if the user installed Playwright.

    Never bundled (a Chromium download is ~150 MB). Provided as a seam for
    users who want browser-identical fidelity automatically.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        return PdfResult(
            False, "playwright",
            reason=(
                "Playwright is not installed. It is optional and not bundled "
                "(it downloads a ~150 MB Chromium). `pip install playwright && "
                f"playwright install chromium` to enable it. ({exc})"
            ),
            fallback="browser",
        )
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            page.pdf(path=out_path, print_background=True, prefer_css_page_size=True)
            browser.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("Playwright render failed", exc_info=True)
        return PdfResult(False, "playwright", reason=f"Playwright failed ({exc}).", fallback="browser")
    return PdfResult(True, "playwright", path=out_path)


_RENDERERS = {
    "weasyprint": _render_weasyprint,
    "browser": _render_browser,
    "playwright": _render_playwright,
}


# --- entry point --------------------------------------------------------------


def render_pdf(html: str, out_path: str, engine: str = DEFAULT_ENGINE) -> PdfResult:
    """Render report ``html`` to ``out_path`` with the chosen ``engine``.

    Enforces the offline guarantee first, then dispatches. On a WeasyPrint
    (or Playwright) failure the result carries ``ok=False`` and a
    ``fallback`` hint — the caller decides whether to auto-fall-back to
    browser print. This function itself never raises for a renderer failure;
    it only raises :class:`PdfError` for an external-URL violation.
    """
    assert_offline(html)
    renderer = _RENDERERS.get(engine)
    if renderer is None:
        raise PdfError(f"unknown PDF engine {engine!r}; valid: {', '.join(PDF_ENGINES)}")
    return renderer(html, out_path)


def render_pdf_with_fallback(html: str, out_path: str, engine: str = DEFAULT_ENGINE) -> PdfResult:
    """Render, automatically degrading to browser print on a recoverable miss.

    This is what the GUI and CLI call: try the requested engine; if it fails
    with a ``browser`` fallback hint, write the HTML instead and return that
    (still ``ok=True``, engine ``browser``) so the user gets a usable artifact
    rather than an error.
    """
    result = render_pdf(html, out_path, engine)
    if not result.ok and result.fallback == "browser":
        log.info("PDF engine %s unavailable — falling back to browser print", engine)
        fallback = _render_browser(html, out_path)
        fallback.reason = f"{result.reason} {fallback.reason}"
        fallback.engine = "browser"
        return fallback
    return result
