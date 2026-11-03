"""FastAPI app: enter a ticker, get the report.

Run locally:   .venv/bin/python -m uvicorn fund_analyzer.web.app:app --port 8000
Production:    see Dockerfile (ONE process — the cache and limits live in memory).

Routes: /  /go  /fund/{T}  /stock/{T}  /healthz  /terms  /privacy  /robots.txt
        /ops/stats  (only when OPS_TOKEN is set; send it as ?token= or X-Ops-Token)
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..security import sanitize_ticker
from . import pages
from .service import Limits, ReportService

log = logging.getLogger("fund_analyzer.web")


def _setup_logging() -> None:
    """uvicorn only configures its own loggers; give ours (build results,
    limit hits, crashes) a stdout handler so they show up in the host's logs."""
    web = logging.getLogger("fund_analyzer.web")
    if not web.handlers:
        h = logging.StreamHandler()
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        web.addHandler(h)
        web.setLevel(logging.INFO)
        web.propagate = False

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _html(body: str, status: int = 200, cache: str = "no-store", **headers: str) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": cache, **headers})


def create_app(service: ReportService | None = None) -> FastAPI:
    if service is None:
        cache_dir = Path(os.environ.get("REPORT_CACHE_DIR") or Path(tempfile.gettempdir()) / "fa_reports")
        service = ReportService(cache_dir, Limits.from_env())
    _setup_logging()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.service = service
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    log.info("web limits: %s", service.limits)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in _SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return _html(pages.message("Page not found", "There's nothing at this address."), 404)
        return _html(pages.message("Something went wrong", "Please try again."), exc.status_code)

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)        # details to logs only
        return _html(pages.message("Something went wrong", "Please try again in a moment."), 500)

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return _html(pages.home(), cache="public, max-age=300")

    @app.get("/go")
    async def go(q: str = "", kind: str = "fund"):
        kind = kind if kind in ("fund", "stock") else "fund"
        try:
            ticker = sanitize_ticker(q.strip())
        except ValueError:
            return _html(pages.home(error="That doesn't look like a ticker. Use letters, digits, dots or dashes, e.g. QQQ or BRK-B.",
                                    kind=kind, value=q[:12]), 400)
        return RedirectResponse(f"/{kind}/{ticker}", status_code=303)

    async def report(kind: str, raw: str, request: Request):
        try:
            ticker = sanitize_ticker(raw)
        except ValueError:
            return _html(pages.message("Not a valid ticker", "Use letters, digits, dots or dashes, e.g. QQQ or BRK-B."), 400)
        if raw != ticker:                                   # /fund/qqq → /fund/QQQ (one URL per report)
            return RedirectResponse(f"/{kind}/{ticker}", status_code=301)
        ip = request.client.host if request.client else "unknown"
        out = service.request(kind, ticker, ip)
        if out.state == "ready":
            text = out.path.read_text(encoding="utf-8", errors="replace")
            return _html(_dress_report(text, kind, ticker), cache="public, max-age=600")
        if out.state == "building":
            elapsed = int(time.time() - out.job.created)
            return _html(pages.building(kind, ticker, elapsed))
        if out.state == "failed":
            return _html(pages.not_built(kind, ticker), 404)
        return _html(pages.message("Please slow down", out.message, retry=True), 429,
                     **{"Retry-After": str(out.retry_after)})

    @app.get("/fund/{ticker}", response_class=HTMLResponse)
    async def fund(ticker: str, request: Request):
        return await report("fund", ticker, request)

    @app.get("/stock/{ticker}", response_class=HTMLResponse)
    async def stock(ticker: str, request: Request):
        return await report("stock", ticker, request)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}                                 # cheap: no data-provider calls

    @app.get("/terms", response_class=HTMLResponse)
    async def terms():
        return _html(pages.TERMS, cache="public, max-age=3600")

    @app.get("/privacy", response_class=HTMLResponse)
    async def privacy():
        return _html(pages.PRIVACY, cache="public, max-age=3600")

    @app.get("/robots.txt", response_class=PlainTextResponse)
    async def robots():
        return "User-agent: *\nAllow: /\nDisallow: /go\nDisallow: /ops/\n"

    @app.get("/ops/stats")
    async def ops_stats(request: Request, token: str = ""):
        expected = os.environ.get("OPS_TOKEN", "")
        given = token or request.headers.get("x-ops-token", "")
        if not expected or not hmac.compare_digest(given, expected):
            raise StarletteHTTPException(status_code=404)
        return JSONResponse(service.snapshot(), headers={"Cache-Control": "no-store"})

    return app


def _insert_after(text: str, tag: str, addition: str) -> str:
    """Insert right after the first opening ``tag``; prepend if it's missing.

    Matches on the original string: lower() can change a string's length ("İ"),
    which would shift every index taken from the lowered copy.
    """
    match = re.search(rf"<{tag}\b[^>]*>", text, re.IGNORECASE)
    return text[: match.end()] + addition + text[match.end() :] if match else addition + text


def _dress_report(report_html: str, kind: str, ticker: str) -> str:
    """Add the site's chrome around a report. The stylesheet goes last so it
    overrides the report's own CSS, which sits inside <body>."""
    text = _insert_after(report_html, "head", pages.report_head(kind, ticker))
    text = _insert_after(text, "body", pages.report_bar(kind, ticker))
    style = f"<style>{pages.REPORT_CSS}</style>"
    end = text.rfind("</body>")                 # the report builders emit lowercase tags
    return text[:end] + style + text[end:] if end != -1 else text + style


app = create_app() if os.environ.get("FA_WEB_NO_AUTOCREATE") != "1" else None
