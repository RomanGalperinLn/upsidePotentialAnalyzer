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
:root{--bg:#f3f4f6;--fg:#1c1e21;--muted:#5a6472;--card:#fff;--line:#d8dce2;--accent:#1f4e79;--solid:#1f4e79;--on-solid:#fff;--panel:#eaf0f6;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#14171b;--fg:#e8eaed;--muted:#a2abb6;--card:#1d2127;--line:#343a43;--accent:#8fbbe3;--solid:#8fbbe3;--on-solid:#10202e;--panel:#1b2733;--bad:#ff8a80}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
a{color:var(--accent)}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.top{border-bottom:1px solid var(--line);background:var(--card)}
.top div{max-width:880px;margin:0 auto;padding:12px 20px}
.brand{display:inline-flex;align-items:center;gap:10px;font-weight:700;color:var(--fg);text-decoration:none}
.brand svg{width:26px;height:26px;flex:none}
main{max-width:880px;margin:0 auto;padding:40px 20px 32px}
h1{font-size:clamp(1.7rem,5vw,2.5rem);line-height:1.15;letter-spacing:-.02em;margin:0 0 12px}
h2{font-size:1.1rem;margin:36px 0 12px}
.lead{font-size:1.1rem;color:var(--muted);max-width:60ch;margin:0}
.muted{color:var(--muted)}
.finder{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:28px 0 16px}
.finder form{display:flex;flex-wrap:wrap;gap:10px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:10px;padding:3px;margin:0;background:var(--bg)}
.seg label{cursor:pointer}.seg input{position:absolute;opacity:0}
.seg span{display:block;min-height:42px;padding:9px 18px;border-radius:7px;font-weight:600;color:var(--muted)}
.seg input:checked+span{background:var(--solid);color:var(--on-solid)}
.seg input:focus-visible+span{outline:3px solid var(--accent);outline-offset:2px}
.finder input[type=text]{flex:1 1 200px;min-width:0;min-height:50px;font-size:1.15rem;font-weight:600;letter-spacing:.03em;padding:10px 14px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--fg);text-transform:uppercase}
.finder input[type=text]::placeholder{text-transform:none;letter-spacing:0;font-weight:400;color:var(--muted)}
.go{min-height:50px;font-size:1rem;font-weight:700;padding:10px 22px;border:0;border-radius:10px;background:var(--solid);color:var(--on-solid);cursor:pointer}
.go:hover{filter:brightness(1.12)}
.try{display:flex;flex-wrap:wrap;gap:8px 20px;margin-top:14px;font-size:.92rem;color:var(--muted)}
.try div{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px}
.try b{font-weight:600}
.try a{padding:3px 10px;border:1px solid var(--line);border-radius:999px;text-decoration:none;color:var(--fg);font-weight:600}
.try a:hover{border-color:var(--accent);color:var(--accent)}
.notice{background:var(--panel);border-left:4px solid var(--accent);border-radius:0 10px 10px 0;padding:12px 16px;margin:16px 0;font-size:.95rem}
.features{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;padding:0;margin:0;list-style:none}
.features li{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;font-size:.93rem;color:var(--muted)}
.features b{display:block;color:var(--fg);margin-bottom:2px}
.error{color:var(--bad);font-weight:600;margin:10px 0 0}
.status{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin:24px 0}
.status p{margin:0}.status p+p{margin-top:10px}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden;margin:14px 0}
.bar i{display:block;width:35%;height:100%;border-radius:3px;background:var(--solid);animation:slide 1.6s ease-in-out infinite}
@keyframes slide{from{transform:translateX(-100%)}to{transform:translateX(290%)}}
@media (prefers-reduced-motion:reduce){.bar i{animation:none;width:100%;opacity:.5}}
footer{max-width:880px;margin:0 auto;padding:16px 20px 32px;font-size:.85rem;color:var(--muted)}
footer div{border-top:1px solid var(--line);padding-top:14px}
footer p{margin:0 0 6px}footer a{color:var(--muted)}
@media (max-width:540px){.seg{display:flex;width:100%}.seg label{flex:1;text-align:center}.go{width:100%}main{padding-top:28px}}
"""

_MARK = ('<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" fill="#1f4e79"/>'
         '<path d="M7 22l6-6 4 4 8-9" stroke="#fff" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>')
FAVICON = ("<link rel=\"icon\" href=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
           "%3Crect width='32' height='32' rx='7' fill='%231f4e79'/%3E%3Cpath d='M7 22l6-6 4 4 8-9' stroke='white' "
           "stroke-width='3' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E\">")

_EXAMPLE_FUNDS = ("QQQ", "SPY", "VTI", "ARKK", "ARTSX", "XLK")
_EXAMPLE_STOCKS = ("AAPL", "MSFT", "NVDA")


def _e(s: str) -> str:
    return html.escape(s, quote=True)


def _footer() -> str:
    return (f'<footer><div><p>{_e(SITE_DISCLAIMER)}</p>'
            f'<p><a href="/">Home</a> · <a href="/terms">Terms</a> · <a href="/privacy">Privacy</a></p></div></footer>')


def page(title: str, body: str, *, description: str = "", refresh: int | None = None) -> str:
    meta_refresh = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    desc = _e(description or "Enter a fund or stock ticker and get an automated research report: "
                             "holdings, analyst-target upside, benchmarks and risk.")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{meta_refresh}
<title>{_e(title)}</title><meta name="description" content="{desc}">
<meta property="og:title" content="{_e(title)}"><meta property="og:description" content="{desc}">
<meta property="og:type" content="website">
{FAVICON}
<style>{_CSS}</style></head><body>
<header class="top"><div><a class="brand" href="/">{_MARK}{SITE_NAME}</a></div></header>
<main>{body}</main>{_footer()}</body></html>"""


def home(error: str = "", kind: str = "fund", value: str = "") -> str:
    err = f'<p class="error" role="alert">{_e(error)}</p>' if error else ""
    checked = lambda k: " checked" if k == kind else ""
    funds = "".join(f'<a href="/fund/{t}">{t}</a>' for t in _EXAMPLE_FUNDS)
    stocks = "".join(f'<a href="/stock/{t}">{t}</a>' for t in _EXAMPLE_STOCKS)
    body = f"""<h1>See what's inside a fund and how its holdings compare with analyst targets.</h1>
<p class="lead">Enter a ticker for a full research report: holdings, analyst-target upside, benchmark fit, risk and costs, with every source and date shown.</p>
<section class="finder" aria-label="Find a report">
<form action="/go" method="get">
  <fieldset class="seg"><legend class="sr">Report type</legend>
    <label><input type="radio" name="kind" value="fund"{checked("fund")}><span>Fund</span></label>
    <label><input type="radio" name="kind" value="stock"{checked("stock")}><span>Stock</span></label>
  </fieldset>
  <input type="text" name="q" value="{_e(value)}" placeholder="Ticker, e.g. QQQ" maxlength="12" autocomplete="off" autocapitalize="characters" spellcheck="false" aria-label="Ticker" required autofocus>
  <button class="go" type="submit">Get report</button>
</form>{err}
<div class="try"><div><b>Funds</b>{funds}</div><div><b>Stocks</b>{stocks}</div></div>
</section>
<div class="notice"><b>{_e(SITE_DISCLAIMER)}</b> {_e(DISCLAIMER)}</div>
<h2>What's in a fund report</h2>
<ul class="features">
<li><b>Holdings and upside</b>Each position, its weight, and the gap between its price and the analyst consensus target.</li>
<li><b>Benchmark fit</b>Which index the fund is measured against, and how closely it tracks that index.</li>
<li><b>Performance and risk</b>Returns, volatility and sensitivity next to the benchmark.</li>
<li><b>Costs and changes</b>Fees, allocation against the benchmark, and how the holdings have shifted.</li>
</ul>
<p class="muted" style="margin:20px 0 0">A new report usually takes under a minute. After that it opens instantly for everyone for the next few hours.</p>"""
    return page(SITE_NAME, body)


def building(kind: str, ticker: str, elapsed: int) -> str:
    body = f"""<h1>Building the {kind} report for {_e(ticker)}</h1>
<div class="status" role="status">
<div class="bar"><i></i></div>
<p>Fetching holdings, prices and analyst data. {elapsed}s so far.</p>
<p class="muted">This usually takes under a minute. The report opens here by itself when it's ready.</p>
</div>"""
    return page(f"Building {ticker} report · {SITE_NAME}", body, refresh=4)


def message(title: str, text: str, *, retry: bool = False) -> str:
    extra = '<p><a href="">Try again</a></p>' if retry else ""
    body = f'<h1>{_e(title)}</h1><div class="status"><p>{_e(text)}</p></div>{extra}<p><a href="/">← Search another ticker</a></p>'
    return page(f"{title} · {SITE_NAME}", body)


def not_built(kind: str, ticker: str) -> str:
    other = "stock" if kind == "fund" else "fund"
    body = (f'<h1>No report for {_e(ticker)}</h1><div class="status">'
            f'<p>The data sources returned nothing usable for <b>{_e(ticker)}</b> as a {kind}. '
            f'Check the spelling, or try it as a <a href="/{other}/{_e(ticker)}">{other}</a>.</p>'
            f'<p class="muted">Bond funds, money-market funds and very new listings often lack the data a report needs.</p></div>'
            f'<p><a href="/">← Search another ticker</a></p>')
    return page(f"No report for {ticker} · {SITE_NAME}", body)


# --- chrome added around a served report --------------------------------------
# Web-only: applied at serve time, so the PDF and desktop reports are untouched.

REPORT_CSS = """
body{padding:0!important}
.fa-bar{background:#1c1e21;color:#e8eaed;font:14px/1.3 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.fa-bar>div{max-width:1120px;margin:0 auto;padding:8px 16px;display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;justify-content:space-between}
.fa-bar a{color:#fff;font-weight:700;text-decoration:none;display:inline-flex;align-items:center;gap:8px}
.fa-bar svg{width:22px;height:22px}
.fa-bar form{display:flex;gap:6px;flex:0 1 240px;min-width:0}
.fa-bar input{flex:1;min-width:0;height:34px;padding:0 10px;border:1px solid #4a5058;border-radius:7px;background:#2a2e33;color:#fff;font-family:inherit;font-size:14px;font-weight:600;text-transform:uppercase}
.fa-bar input::placeholder{text-transform:none;font-weight:400;color:#a2abb6}
.fa-bar button{height:34px;padding:0 12px;border:0;border-radius:7px;background:#8fbbe3;color:#10202e;font-family:inherit;font-size:14px;font-weight:700;cursor:pointer}
.fa-note{background:#eaf0f6;color:#1c1e21;border-bottom:1px solid #d8dce2;font:13px/1.4 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.fa-note p{max-width:1120px;margin:0 auto;padding:7px 16px}
.page{margin:24px auto!important}
.page img,.page svg{max-width:100%;height:auto}
/* screen only: a portrait printed page also matches 760px, and paper can't scroll a table */
@media screen and (max-width:760px){
  .page{margin:0 auto!important;padding:20px 16px!important;box-shadow:none!important}
  h1{font-size:22px!important}
  .page table{display:block;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}
  /* not group headers: their colspan cells are wider than the screen */
  .page table thead tr:last-child th:first-child:not(.group),.page table tbody td:first-child{position:sticky;left:0;box-shadow:1px 0 0 #d8dce2}
  .page table tbody td:first-child{background:#fff}
  .page table thead tr:last-child th:first-child:not(.group){background:var(--panel);z-index:1}  /* every th is sticky, so later ones would paint over it */
  .fa-bar>div{flex-wrap:nowrap}
  .fa-bar a span{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
  .fa-bar form{flex:1 1 auto}
  .fa-bar input{font-size:16px}
}
@media print{.fa-bar,.fa-note{display:none}}
"""


def report_bar(kind: str, ticker: str) -> str:
    """Top of a served report: way home, look up another ticker, disclaimer."""
    return (f'<header class="fa-bar"><div><a href="/">{_MARK}<span>{SITE_NAME}</span></a>'
            f'<form action="/go" method="get"><input type="hidden" name="kind" value="{_e(kind)}">'
            f'<input type="text" name="q" placeholder="Another {_e(kind)}" maxlength="12" autocomplete="off" '
            f'autocapitalize="characters" spellcheck="false" aria-label="Ticker" required>'
            f'<button type="submit">Go</button></form></div></header>'
            f'<div class="fa-note"><p>{_e(SITE_DISCLAIMER)}</p></div>')


def report_head(kind: str, ticker: str) -> str:
    """Link-preview tags and favicon, so a shared /fund/QQQ link previews properly."""
    title = _e(f"{ticker} {kind} report · {SITE_NAME}")
    desc = _e(f"Automated research report for {ticker}: holdings, analyst-target upside, benchmarks and risk."
              if kind == "fund" else
              f"Automated research report for {ticker}: price, analyst targets and fundamentals.")
    return (f'<meta property="og:title" content="{title}"><meta property="og:description" content="{desc}">'
            f'<meta property="og:type" content="article"><meta name="description" content="{desc}">{FAVICON}')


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
