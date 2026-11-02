"""HTML for the website's own pages. Every visible sentence here must pass the
app's banned-phrase filter (tests/test_web.py enforces it)."""
from __future__ import annotations

import html

from ..report.text import DISCLAIMER

SITE_NAME = "Upside Potential Analyzer"
SITE_DISCLAIMER = (
    "Automated analytical summaries for research. Not investment advice. "
    "Figures come from third-party data that may be delayed or wrong."
)

_CSS = """
:root{--bg:#f7f7f5;--fg:#1d1d1b;--muted:#6b6b66;--card:#fff;--line:#e3e2dc;--accent:#2457c5;--warn:#fff6e0;--warnline:#e9cf86;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#151513;--fg:#ecebe6;--muted:#a3a29b;--card:#1f1f1c;--line:#34332e;--accent:#8fb0ff;--warn:#2b2412;--warnline:#6b5a26;--bad:#ff8a80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 16px 48px}
h1{font-size:1.8rem;margin:0 0 4px}h2{font-size:1.15rem;margin:28px 0 10px}
a{color:var(--accent)}.muted{color:var(--muted)}
.notice{background:var(--warn);border:1px solid var(--warnline);border-radius:10px;padding:12px 14px;margin:20px 0;font-size:.95rem}
form.search{display:flex;flex-wrap:wrap;gap:8px;margin:24px 0 8px}
form.search input[type=text]{flex:1 1 220px;min-width:0;font-size:1.1rem;padding:12px 14px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--fg);text-transform:uppercase}
form.search select,form.search button{font-size:1rem;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
form.search button{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600;cursor:pointer}
.chips{display:flex;flex-wrap:wrap;gap:8px}.chips a{padding:6px 12px;border:1px solid var(--line);border-radius:999px;background:var(--card);text-decoration:none;color:inherit}
.error{color:var(--bad);font-weight:600}
.spinner{width:28px;height:28px;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin 1s linear infinite;display:inline-block;vertical-align:middle;margin-right:10px}
@keyframes spin{to{transform:rotate(360deg)}}
footer{margin-top:40px;padding-top:16px;border-top:1px solid var(--line);font-size:.85rem;color:var(--muted)}
footer a{color:var(--muted)}
"""

_EXAMPLE_FUNDS = ("QQQ", "SPY", "VTI", "ARKK", "ARTSX", "XLK")
_EXAMPLE_STOCKS = ("AAPL", "MSFT", "NVDA")


def _e(s: str) -> str:
    return html.escape(s, quote=True)


def _footer() -> str:
    return (f'<footer><p>{_e(SITE_DISCLAIMER)}</p>'
            f'<p><a href="/">Home</a> · <a href="/terms">Terms</a> · <a href="/privacy">Privacy</a></p></footer>')


def page(title: str, body: str, *, description: str = "", refresh: int | None = None) -> str:
    meta_refresh = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    desc = _e(description or "Enter a fund or stock ticker and get an automated research report: "
                             "holdings, analyst-target upside, benchmarks and risk.")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{meta_refresh}
<title>{_e(title)}</title><meta name="description" content="{desc}">
<meta property="og:title" content="{_e(title)}"><meta property="og:description" content="{desc}">
<meta property="og:type" content="website">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%232457c5'/%3E%3Cpath d='M7 22l6-6 4 4 8-9' stroke='white' stroke-width='3' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>{_CSS}</style></head><body><main>{body}{_footer()}</main></body></html>"""


def home(error: str = "", kind: str = "fund", value: str = "") -> str:
    err = f'<p class="error" role="alert">{_e(error)}</p>' if error else ""
    sel = lambda k: " selected" if k == kind else ""
    chips_f = "".join(f'<a href="/fund/{t}">{t}</a>' for t in _EXAMPLE_FUNDS)
    chips_s = "".join(f'<a href="/stock/{t}">{t}</a>' for t in _EXAMPLE_STOCKS)
    body = f"""<h1>{SITE_NAME}</h1>
<p class="muted">Type a fund or stock ticker to get an automated research report — the same one the desktop app builds.</p>
<form class="search" action="/go" method="get">
  <select name="kind" aria-label="Report type"><option value="fund"{sel("fund")}>Fund</option><option value="stock"{sel("stock")}>Stock</option></select>
  <input type="text" name="q" value="{_e(value)}" placeholder="e.g. QQQ" maxlength="12" autocomplete="off" autocapitalize="characters" spellcheck="false" aria-label="Ticker" required autofocus>
  <button type="submit">Get report</button>
</form>{err}
<div class="notice"><b>{_e(SITE_DISCLAIMER)}</b><br>{_e(DISCLAIMER)}</div>
<h2>Funds</h2><div class="chips">{chips_f}</div>
<h2>Stocks</h2><div class="chips">{chips_s}</div>
<p class="muted" style="margin-top:24px">A new report takes about one to two minutes to build; after that it's cached and opens instantly for everyone for a few hours.</p>"""
    return page(SITE_NAME, body)


def building(kind: str, ticker: str, elapsed: int) -> str:
    label = "fund" if kind == "fund" else "stock"
    body = f"""<h1>Building the {label} report for {_e(ticker)}</h1>
<p><span class="spinner" aria-hidden="true"></span>Fetching holdings, prices and analyst data… {elapsed}s so far.</p>
<p class="muted">This usually takes one to two minutes. The page refreshes by itself and opens the report when it's ready — you can leave it open.</p>"""
    return page(f"Building {ticker} report · {SITE_NAME}", body, refresh=4)


def message(title: str, text: str, *, retry: bool = False) -> str:
    extra = '<p><a href="">Try again</a></p>' if retry else ""
    body = f'<h1>{_e(title)}</h1><p>{_e(text)}</p>{extra}<p><a href="/">← Search another ticker</a></p>'
    return page(f"{title} · {SITE_NAME}", body)


def not_built(kind: str, ticker: str) -> str:
    other = "stock" if kind == "fund" else "fund"
    body = (f'<h1>No report for {_e(ticker)}</h1>'
            f'<p>The data sources returned nothing usable for <b>{_e(ticker)}</b> as a {kind}. '
            f'Check the spelling, or try it as a <a href="/{other}/{_e(ticker)}">{other}</a>.</p>'
            f'<p class="muted">Bond funds, money-market funds and very new listings often lack the data a report needs.</p>'
            f'<p><a href="/">← Search another ticker</a></p>')
    return page(f"No report for {ticker} · {SITE_NAME}", body)


def report_bar(kind: str, ticker: str) -> str:
    """Thin bar injected at the top of a served report: way back + disclaimer."""
    return ('<div style="font:14px/1.4 system-ui,sans-serif;background:#1d1d1b;color:#ecebe6;padding:8px 16px;'
            'display:flex;flex-wrap:wrap;gap:4px 16px;align-items:center">'
            f'<a href="/" style="color:#8fb0ff;font-weight:600;text-decoration:none">← {SITE_NAME}</a>'
            f'<span style="opacity:.8">{_e(SITE_DISCLAIMER)}</span></div>')


TERMS = page(f"Terms · {SITE_NAME}", f"""<h1>Terms of use</h1>
<p>This site produces automated, descriptive summaries of public market data for research and education.</p>
<ul>
<li><b>Not advice.</b> Nothing here is investment, legal or tax advice, or an offer or solicitation of any kind. Decisions you make are your own.</li>
<li><b>Data may be wrong.</b> Holdings, prices and analyst targets come from third-party sources and may be delayed, incomplete or inaccurate. Each report names its sources and as-of dates.</li>
<li><b>No warranty.</b> The site is provided as is, with no guarantee of availability or accuracy.</li>
<li><b>Fair use.</b> Automated or bulk requests are rate-limited and may be blocked.</li>
</ul>""")

PRIVACY = page(f"Privacy · {SITE_NAME}", """<h1>Privacy</h1>
<ul>
<li><b>No accounts</b> and no personal data collected. There is nothing to sign up for.</li>
<li><b>No cookies or trackers.</b></li>
<li><b>Server logs:</b> like any website, the server records requests (time, page, IP address) for operations and abuse prevention. Your IP is also held briefly in memory to enforce rate limits.</li>
<li>Reports are generated from public market data and are the same for every visitor.</li>
</ul>""")
