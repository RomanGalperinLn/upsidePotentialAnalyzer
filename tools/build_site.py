"""Build the static website: one report page per ticker plus a home page.

    python tools/build_site.py [--out _site] [--only QQQ AAPL]

Runs the same CLI the desktop app uses (``fund_analyzer report`` /
``stock-report``) for every ticker in ``site/tickers.json`` and writes
``_site/fund/<T>.html``, ``_site/stock/<T>.html`` and ``_site/index.html``.
A ticker that fails is listed on the home page as unavailable rather than
breaking the whole build. No API key is required; with ``FMP_API_KEY`` set the
stock pages include the FMP-powered sections. Pages are static, so the key
never reaches a visitor.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fund_analyzer.report.narrative import check_compliance  # noqa: E402
from fund_analyzer.report.text import DISCLAIMER  # noqa: E402
from fund_analyzer.security import sanitize_ticker  # noqa: E402

PER_TICKER_TIMEOUT = 15 * 60

SITE_DISCLAIMER = (
    "Automated analytical summaries for research. Not investment advice. "
    "Figures come from third-party data that may be delayed or wrong."
)


@dataclass
class PageResult:
    kind: str          # "fund" | "stock"
    ticker: str
    ok: bool
    seconds: float
    detail: str = ""

    @property
    def href(self) -> str:
        return f"{self.kind}/{self.ticker}.html"


def load_tickers(path: Path) -> dict[str, list[str]]:
    cfg = json.loads(path.read_text())
    out = {}
    for kind in ("funds", "stocks"):
        out[kind] = [sanitize_ticker(t) for t in cfg.get(kind, [])]
    return out


def build_page(kind: str, ticker: str, out_dir: Path) -> PageResult:
    target = out_dir / kind / f"{ticker}.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = ([sys.executable, "-m", "fund_analyzer", "report", ticker, "--yes", "--out", str(target)]
           if kind == "fund" else
           [sys.executable, "-m", "fund_analyzer", "stock-report", ticker, "--out", str(target)])
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=PER_TICKER_TIMEOUT)
        ok = proc.returncode == 0 and target.exists() and target.stat().st_size > 0
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] if not ok else []
        detail = tail[0][:200] if tail else ""
    except subprocess.TimeoutExpired:
        ok, detail = False, f"timed out after {PER_TICKER_TIMEOUT // 60} min"
    if not ok and target.exists():
        target.unlink()
    return PageResult(kind, ticker, ok, time.monotonic() - start, detail)


def render_index(results: list[PageResult], built_at: dt.datetime) -> str:
    """Home page. Pure function (tested offline); all text passes check_compliance."""
    def cards(kind: str) -> str:
        items = []
        for r in (r for r in results if r.kind == kind):
            t = html.escape(r.ticker)
            if r.ok:
                items.append(f'<a class="card" href="{html.escape(r.href)}"><b>{t}</b><span>View report →</span></a>')
            else:
                items.append(f'<div class="card off"><b>{t}</b><span>Unavailable in this update</span></div>')
        return "\n".join(items) or '<p class="muted">None configured.</p>'

    stamp = built_at.strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Upside Potential Analyzer</title>
<meta name="description" content="Daily automated research reports on funds and stocks: holdings, analyst-target upside, benchmarks and risk.">
<meta property="og:title" content="Upside Potential Analyzer">
<meta property="og:description" content="Daily automated research reports on funds and stocks.">
<style>
:root{{--bg:#f7f7f5;--fg:#1d1d1b;--muted:#6b6b66;--card:#fff;--line:#e3e2dc;--accent:#2457c5;--warn:#fff6e0;--warnline:#e9cf86}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151513;--fg:#ecebe6;--muted:#a3a29b;--card:#1f1f1c;--line:#34332e;--accent:#8fb0ff;--warn:#2b2412;--warnline:#6b5a26}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:960px;margin:0 auto;padding:32px 16px 48px}}
h1{{font-size:1.8rem;margin:0 0 4px}}h2{{font-size:1.1rem;margin:32px 0 12px}}
.muted{{color:var(--muted)}}
.notice{{background:var(--warn);border:1px solid var(--warnline);border-radius:10px;padding:12px 14px;margin:20px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}}
.card{{display:flex;flex-direction:column;gap:4px;padding:16px;background:var(--card);border:1px solid var(--line);border-radius:12px;color:inherit;text-decoration:none}}
a.card:hover{{border-color:var(--accent)}}.card b{{font-size:1.2rem}}.card span{{color:var(--accent);font-size:.9rem}}
.card.off span{{color:var(--muted)}}
footer{{margin-top:40px;font-size:.85rem;color:var(--muted)}}
</style></head><body><main>
<h1>Upside Potential Analyzer</h1>
<p class="muted">Updated {html.escape(stamp)} · reports regenerate every weekday</p>
<div class="notice"><b>{html.escape(SITE_DISCLAIMER)}</b><br>{html.escape(DISCLAIMER)}</div>
<h2>Funds</h2><div class="grid">{cards("fund")}</div>
<h2>Stocks</h2><div class="grid">{cards("stock")}</div>
<footer>Holdings are disclosed on a lag and analyst targets change daily. Each report states its data sources and as-of dates.</footer>
</main></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "_site"))
    ap.add_argument("--tickers", default=str(ROOT / "site" / "tickers.json"))
    ap.add_argument("--only", nargs="*", help="build just these tickers (debugging)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = load_tickers(Path(args.tickers))
    only = {sanitize_ticker(t) for t in args.only} if args.only else None
    print(f"FMP key present: {bool(os.getenv('FMP_API_KEY'))}", flush=True)

    results: list[PageResult] = []
    for kind, tickers in (("fund", cfg["funds"]), ("stock", cfg["stocks"])):
        for t in tickers:
            if only and t not in only:
                continue
            r = build_page(kind, t, out_dir)
            results.append(r)
            print(f"{'OK  ' if r.ok else 'FAIL'} {kind:5} {t:6} {r.seconds:6.1f}s {r.detail}", flush=True)

    page = render_index(results, dt.datetime.now(dt.timezone.utc))
    # The fixed DISCLAIMER ("sell-side analyst consensus") is exempt, as in the
    # reports; everything else on the page must pass the banned-phrase filter.
    problems = check_compliance(page.replace(html.escape(DISCLAIMER), ""))
    if problems:
        print(f"home page failed compliance check: {problems}", file=sys.stderr)
        return 2
    (out_dir / "index.html").write_text(page)
    (out_dir / "robots.txt").write_text("User-agent: *\nAllow: /\n")

    ok = sum(r.ok for r in results)
    print(f"built {ok}/{len(results)} pages -> {out_dir}")
    return 0 if ok else 1          # fail only when nothing at all could be built


if __name__ == "__main__":
    sys.exit(main())
