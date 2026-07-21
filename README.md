# fund_analyzer

Blend sell-side analyst price-target upside across a fund's holdings — with
full issuer holdings files, fund-overlap analysis, snapshot history, and
three switchable upside modes (v2).

Give it an ETF or mutual-fund **ticker** (`QQQ`, `VUG`, `ARKK`, `VTSAX`); it
fetches the fund's top 10 holdings and weights, looks up each holding's
current price and analyst consensus price target, computes per-holding upside
`(target − price) / price`, and reports a **weight-blended upside** with
explicit coverage disclosure.

Data source: Yahoo Finance via [yfinance](https://github.com/ranaroussi/yfinance)
(free). The provider layer is deliberately swappable — see
[Swapping the data provider](#swapping-the-data-provider).

## Install

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # yfinance is pinned — see note below
```

Requires Python ≥ 3.10.

> **Why the pin?** yfinance breaks periodically when Yahoo changes endpoints;
> unpinned installs are the usual cause of sudden failures. This project was
> developed and live-schema-verified against `yfinance==1.2.0` (the
> `top_holdings` DataFrame returned `['Name', 'Holding Percent']` with
> fraction-scaled weights). The full defensive alias/fallback logic for other
> schema variants is kept regardless.

## Usage

```bash
python -m fund_analyzer QQQ                    # full report for an ETF
python -m fund_analyzer VTSAX                  # mutual funds work too
python -m fund_analyzer qqq --top 5            # input is normalized ($qqq, " QQQ " …)
python -m fund_analyzer QQQ --json out.json --csv out.csv
python -m fund_analyzer QQQ --no-cache --verbose
python -m fund_analyzer                        # no ticker → interactive prompt
```

Options: `--top N` (default 10; Yahoo provides at most 10), `--json PATH`,
`--csv PATH`, `--delay SECONDS` (default 0.3 between per-holding fetches),
`--no-cache`, `--verbose` (DEBUG logging + stack traces).

Failure cases behave like this:

```bash
$ python -m fund_analyzer AAPL
Error: 'AAPL' is a stock, not a fund.            # exit code 1

$ python -m fund_analyzer ZZZZZZ
Error: No holdings data for 'ZZZZZZ'. The ticker may not exist, or Yahoo
may not provide holdings for it (common for non-US funds and some mutual
funds).                                          # exit code 1

$ python -m fund_analyzer "vanguard growth fund"
Error: Enter a ticker, not a fund name.          # exit code 1
```

Ticker input only: fund-name → ticker resolution is an explicit non-goal
(names are ambiguous; the tool refuses to fuzzy-match).

## v2 features

### Full holdings from issuer files

For registered ETFs the tool downloads the issuer's **complete daily holdings
file** instead of Yahoo's top-10 (validated live against SSGA; iShares and
Invesco parsers built to their documented layouts). The report then shows the
**parsed as-of date**, the source, and an explicit **unanalyzed tail**.
Depth is configurable: analyze in weight order until 90% cumulative fund
weight (default, capped at 50 names) or a fixed `top K`:

```bash
python -m fund_analyzer SPY                 # issuer file, default depth
python -m fund_analyzer SPY --depth top25   # top 25 names
python -m fund_analyzer SPY --depth 0.8     # 80% cumulative coverage
python -m fund_analyzer SPY --no-issuer     # force Yahoo top-10
```

Unregistered tickers (and any download/parse failure — issuer sites
bot-block sometimes) fall back to Yahoo top-10 **with a visible note**.
Cash/futures/FX rows are classified from the file's asset-class data (no
quote lookups burned); negative weights (payables/shorts) are carried
through with their sign and never join a blend.

**Issuer holdings registry** (`fund_analyzer/data/issuer_registry.json`):
maps `TICKER → {issuer, format, url}`. Formats: `ishares_csv`, `ssga_xlsx`,
`invesco_csv`, `ark_csv`. Add your own entries; `{ticker}`/`{ticker_lower}`
substitute into the URL. Shipped registry covers IVV, IWM, EFA (iShares),
SPY, DIA, MDY + all nine XL* sector funds (SSGA), QQQ (Invesco), and ARKK,
ARKW, ARKF, ARKG, ARKQ (ARK — validated live). Vanguard is deliberately
absent — their disclosure pipeline is hostile to automated fetching; the
registry seam is where such a source would plug in.

### Concurrent fetching

Quotes fetch on a small thread pool (default 4 workers — deliberately small
as Yahoo politeness, tunable via `--workers`/config). Results keep weight
order; progress counts completions monotonically; one failing symbol still
degrades to a single `n/a` row.

### Concentration & dispersion

The summary shows **HHI** and **effective number of holdings**
`(Σw)²/Σw²` — always with its basis labeled ("over the analyzed 63.0% of
the fund"), because an effective N on a top-10 slice reads very differently.
Per-holding **analyst dispersion** `(high − low)/target` above 60% flags the
row `~` ("wide analyst disagreement — low-conviction target"), and every
chart bar carries a low↔high **conviction whisker**.

### Fund overlap (Compare tab / CLI)

```bash
python -m fund_analyzer overlap QQQ VUG
```

Weighted overlap = `Σ min(w_A, w_B)` over the union of holdings, with the
shared-holdings table and a paired bar chart in the GUI's **Compare** tab.
Symbols are matched after dot/dash canonicalization; **share classes are
never merged** (GOOG ≠ GOOGL) and ADR/home-listing unification is not
attempted. If either side only has top-10 data, a prominent caveat says the
true overlap is likely higher. Exactly two funds (N-way is a non-goal).

### Snapshot history (History tab)

Every successful analysis auto-snapshots into SQLite
(`%LOCALAPPDATA%\FundAnalyzer\history.db`, WAL mode, versioned schema). The
summary then shows a delta line vs the prior run —
`vs last run (2026-06-30): +9.3% → +8.1% — driven mainly by rising prices` —
with the change **attributed** to a target effect (Δtarget at old price) and
a price effect (Δprice at old target) that reconcile with a residual. The
**History** tab charts blended upside over time per fund.

### Upside modes

A segmented control (GUI) / `--mode` (CLI) switches the methodology; chart,
summary, and caveat follow the active mode, and modes are **never averaged**:

- **Analyst** (default) — the v1 analyst-target blend, unchanged.
- **Valuation** — each holding's PE (trailing, forward fallback) vs the
  **median PE of its sector peers within this fund's analyzed set**;
  cheap > 0, rich < 0. Sectors with < 3 usable peers and negative/absent
  earnings are n/a. *"It is a relative-cheapness screen, not a price
  forecast."* A `get_multiples` provider seam awaits true historical
  percentiles from a paid fundamentals API (not built).
- **Implied ±** — options-implied expected move per holding (ATM straddle at
  the nearest expiry ≥ 25 days; zero-bid quotes fall back to last price),
  displayed as non-directional bands with each holding's own horizon, plus
  the fund's **own** implied move beside the holdings-weighted figure — the
  gap reflects index options pricing correlation < 1. Chains are fetched
  only when this mode is active.

### HTML report export

**Export report** writes a single self-contained HTML file (inline CSS,
chart embedded as base64 PNG, zero external requests — it renders from
`file://` with networking disabled and survives email forwarding). Default
name `{FUND}_{date}_report.html`. Need a PDF? Print to PDF from the browser.

### Configuration

`%LOCALAPPDATA%\FundAnalyzer\config.json` (`~/.fundanalyzer/config.json` in
dev), created with defaults on first run:

```json
{
  "holdings_providers": ["issuer", "yahoo"],
  "targets_providers": ["yahoo"],
  "depth": {"coverage_target": 0.9},
  "max_workers": 4,
  "low_coverage_threshold": 0.6,
  "dispersion_flag_threshold": 0.6,
  "holdings_ttl_hours": 24.0,
  "quote_ttl_minutes": 15.0
}
```

CLI flags override config; the GUI reads it at startup; a malformed file is
logged and defaults apply (the file is left in place for inspection).

## Desktop app (GUI)

A CustomTkinter desktop front end ships alongside the CLI:

```bash
pip install -r requirements.txt   # includes customtkinter + matplotlib
python fund_gui.py
```

Type a ticker (or press Return), watch the per-symbol progress bar advance,
and read the blended-upside summary, a styled holdings table, and an embedded
horizontal bar chart of per-holding upside (green up / red down, a dashed line
at the blended value). **Export CSV** writes the raw per-holding data plus
metadata rows.

The GUI is a thin presentation layer: it imports only the engine's
`analyze_fund()` facade (no yfinance, no blend math) and runs every network
call on a background thread, so the window never freezes. All display decisions
live in [fund_gui_logic.py](fund_gui_logic.py) — a stdlib-only module with no
GUI imports — which is why the offline tests need neither a display nor
CustomTkinter.

Prebuilt Windows executable: see [Building the Windows app](#building-the-windows-app).

## v3: Signal scoring & cross-fund screener (FMP-powered)

TipRanks-style signals with the black box removed — and **no API key
required**.

**Two signal sources, selected by `"signals_provider"` in `config.json`:**

| Value | Source | Key | Notes |
|---|---|---|---|
| `"auto"` *(default)* | FMP if a key exists, else Yahoo | optional | recommended |
| `"yahoo"` | Yahoo Finance via yfinance | **none** | free, unmetered, already a dependency |
| `"fmp"` | [Financial Modeling Prep](https://site.financialmodelingprep.com/) | required | richer data, TipRanks-partnership fields |

Out of the box (no key, no setup) the **free Yahoo source** powers all five
sub-scores: analyst recommendation counts, a 6-month insider aggregate (from
SEC Form 4 filings), institutional position direction across the top
disclosed holders, fundamentals, and 200-day momentum. It is unmetered, so
the FMP call-budget governor doesn't apply to it. Honest differences vs FMP,
surfaced in the UI rather than papered over: insider volumes are **share
counts** (not USD), the insider window is Yahoo's fixed **6 months**,
institutional direction covers the **~10 largest disclosed holders rather
than the full 13F universe**, and there are **no TipRanks fields** (none are
fabricated). Every signal surface names the source in use.

Adding an FMP key later upgrades the data with zero code changes — and
`"targets_providers": ["fmp", "yahoo"]` additionally cross-validates
consensus targets, flagging `‡` when the two sources diverge >10% of price.

**Honesty constraints (enforced in code, not decoration):** every composite
is reconstructable by hand from its shown components, raw inputs, and weight
vector; the headline number is each holding's **percentile within its own
fund**, never an absolute rating; missing data shows as **n/a with weights
renormalized over what's present** — never imputed as neutral; every surface
carries: *"This is a factor screen ranking holdings by signal strength, not a
prediction of returns. Signals are lagged (insider/13F filings) and reflect
past positioning."* TipRanks-partnership fields from FMP are labeled as
sourced; we never invent analyst accuracy numbers.

**Signals** (Analyze tab → "Signals ▸" → Fetch): analyst consensus
(buy/hold/sell mix + target upside), insider Form-4 activity (noisy, lightly
weighted), institutional 13F QoQ direction (quarterly, ~45-day lag, as-of
shown), fundamentals ranked within the fund's own holdings, and optional
price-vs-200-day momentum. Fetched lazily and concurrently, cached
(grades 6h / insider 12h / 13F+fundamentals 24h), cost-governed by
`fmp_call_budget`, and persisted to the history DB (schema v2 migration is
automatic and preserves old runs). FMP is also selectable as a **targets
provider** (`"targets_providers": ["fmp", "yahoo"]`) — listing both enables a
`‡` flag when the two sources' consensus targets diverge >10% of price.

**Screener** (Screener tab, or CLI): screens the deduped union of *your
funds'* holdings with fund-membership context:

```bash
python -m fund_analyzer screen --funds QQQ VUG --insider-buying \
    --inst rising --upside-min 0.10 --sort composite --save my-screen
python -m fund_analyzer screen --funds QQQ VUG --load my-screen --yes
```

n/a values never pass a threshold silently (`--include-na` opts them in);
estimated FMP call cost is shown and requires confirmation past the budget;
screens save/load by name into `config.json` (`saved_screens`).

**Endpoint verification note:** FMP rejects unauthenticated requests before
routing (probed 2026-07-20 — a deliberately fake path returns the same 401
as real ones), so exact paths could not be individually confirmed without a
key. All paths live in one editable table (`ENDPOINTS` in
`fund_analyzer/providers/fmp.py`), follow FMP's published `/stable` docs, and
plan-gated endpoints disable themselves gracefully at runtime.

**v3 config keys:** `signals_provider` (`auto`|`yahoo`|`fmp`),
`fmp_api_key` (str), `fmp_rate_limit` (calls/min, 30),
`fmp_call_budget` (250), `signal_weights` (per-component, renormalized over
available), `enable_momentum` (bool), `signal_ttls_hours`
(grades/insider/institutional/fundamentals), `saved_screens`
(`[{name, match: all|any, sort, criteria: [{field, op, value, include_na}]}]`).

## v4: Full research report

A single self-contained HTML document you save, open offline, print to PDF,
and forward — inline CSS, charts embedded as base64 PNG, **zero external
requests**.

```bash
python3 -m fund_analyzer report XLK                      # → XLK_2026-07-20_report.html
python3 -m fund_analyzer report QQQ --benchmarks SPY IWM --window 3Y --open
python3 -m fund_analyzer report SPY --depth top25 --appendix --yes
```

In the GUI: analyze a fund, then **Export Full Report** (runs off-thread with
progress, confirms if the data cost is large, opens the file when done).

The report is deliberately **lean and comparative** — a fund-vs-benchmark
performance and risk view plus holdings upside. (v4.1 removed the dividend,
fundamental/ROE-ROA, per-holding-beta, technical/RSI, signals and correlation
sections that an earlier draft carried, to keep it focused.)

**Contents:** executive dashboard → performance → risk & sensitivity →
holdings detail → conclusion → sources & methodology, with a clickable table
of contents and seven charts interleaved with their sections.

**What it computes.** Total-return (dividend-adjusted) performance rebased to
100 against auto-selected benchmarks; a return table with active return per
period, with the window disclosed when history is short; **fund** beta,
annualized alpha and **R²** against each benchmark (R² always shown beside
beta — a beta whose benchmark explains little is not a reliable number); an
index-sensitivity grid (−20%…+20%) labeled a first-order linear approximation,
never a forecast; volatility, Sharpe, Sortino, tracking error, information
ratio, max drawdown with dates, up/down capture, and VaR at 95/99 both
historical and parametric (the normal figure understates fat tails, which is
why both appear); and sector allocation fund-vs-benchmark. The holdings table
is identity (symbol/name/sector/weight) plus analyst upside
(price/target/upside %/dispersion low–high/analyst count/target source),
n/a-safe with a flag legend.

**Charts:** rebased performance, cumulative excess return, drawdown, beta
scatter, index-sensitivity response, per-holding upside with dispersion
whiskers, and sector allocation.

**Benchmarks are size × style aware.** Because every relative figure (beta,
alpha, R², tracking error, active return, the sensitivity table, sector
comparison) is measured against the benchmark, the report resolves the fund's
**cap tier** (large/mid/small/micro/total-market/multi) and **style**
(value/blend/growth) as two independent axes and picks the primary benchmark
from their intersection — so a **mid-cap fund is compared to a mid-cap index
(e.g. IJH), a small-cap fund to a small-cap index (e.g. IJR), never to the
S&P 500**. A broad total-market secondary (VTI) is added for context but
labeled as such; it never drives the headline metrics.

Tier is read from the fund's stated category and cross-checked against the
**holdings-weighted median market cap** (median, not mean — a few megacaps
would drag a mean upward). Because the analyzed holdings are a fund's
top-*weighted* names, that median skews larger, so it can override the stated
category only when it points to a *smaller* tier (a credible signal that
survives the bias); a larger reading is disclosed as a sampling artifact and
the stated category is kept. The report prints the detected tier, style,
detection method (with the cap value), the primary and secondary benchmarks,
and any discrepancy or SMID/multi-cap compromise. Analyzing an index fund
against its own index is detected and substituted. Everything is overridable:

- `"benchmarks"` — manual override (per-fund `{"VB": ["IWM"]}` or global
  `["SPY"]`), always highest priority;
- `"cap_tier_bounds"` — `{"micro": 3e8, "small": 2e9, "mid": 1e10}` USD upper
  bounds;
- `"benchmark_matrix"` — `{tier: {value/blend/growth: symbol}}`, e.g. swap the
  iShares defaults (IVV/IJH/IJR…) for Russell (IWB/IWR/IWM…).

Malformed config falls back to the documented defaults.

**Compliance.** The report is descriptive and never advisory. The conclusion
is assembled deterministically from computed numbers by templated rules in
`report/narrative.py`; every sentence is tagged with the metric that produced
it, and a banned-phrase guard (buy/sell/hold/should/undervalued/…) is enforced
in code and asserted in tests, so a careless edit fails loudly rather than
shipping advice. Analyst targets are labeled third-party opinion, and the
standing disclaimer appears in the header, conclusion and footer.

**PDF export.** The report generates a real `.pdf` directly from the same HTML
and print stylesheet — there is only one report layout:

```bash
python3 -m fund_analyzer report ARTSX --format pdf              # → ARTSX_..._report.pdf
python3 -m fund_analyzer report QQQ --format both --open        # HTML + PDF
python3 -m fund_analyzer report QQQ --format pdf --pdf-engine browser   # write HTML for manual print
```

In the GUI: **Export PDF** beside **Export Full Report** (off-thread, opens
the result on success).

Two renderers behind one button:

- **WeasyPrint** (default) turns the HTML into a PDF with no browser and no
  user step, honoring the `@media print` CSS (page breaks, repeating table
  headers, page numbers). Its catch is a **native-library chain**
  (GTK/Pango/Cairo/Fontconfig) that is *not* pip-installable: `pip install
  weasyprint` succeeds but rendering needs the GTK runtime on Windows,
  `brew install pango` on macOS, or the libpango/cairo packages on Linux.
- **Browser print** is the guaranteed fallback. If WeasyPrint's native libs
  are missing, the PDF export **degrades automatically** — it writes the HTML
  and tells you to open it and Save-as-PDF (Ctrl/Cmd-P). It never crashes or
  fails silently. You can force this path with `--pdf-engine browser` or
  `"pdf_engine": "browser"` in config.
- **Playwright** (headless Chromium) is an optional higher-fidelity engine.
  It is **not bundled** (a Chromium download is ~150 MB, against the
  single-exe goal); install it yourself (`pip install playwright && playwright
  install chromium`) and select `--pdf-engine playwright`.

**Windows packaging note.** The `.exe` bundles the GTK runtime DLLs (via the
spec's `GTK_RUNTIME_BIN`) so one-click WeasyPrint PDF works on a clean Windows
box; a CI job builds on `windows-latest` and generates a PDF with GTK removed
from PATH to prove only the bundled libs are used. **Bundling GTK adds roughly
40–80 MB to the build.** If that is unacceptable, set `"pdf_engine": "browser"`
and drop the GTK block from the spec — the app then ships browser-print as the
default PDF path with no size cost. A default font is bundled so HTML/CSS text
renders on minimal-font machines (chart text is already rasterized in the
base64 PNGs).

**Config:** `"pdf_engine"` (`weasyprint`|`browser`|`playwright`),
`"pdf_on_export"` (also emit a PDF whenever HTML is exported).

**v4 config keys:** `benchmarks`, `perf_window` (3M/6M/YTD/1Y/3Y/5Y),
`return_frequency` (daily/weekly/monthly), `risk_free_annual` (default 0.04 —
a documented constant; update it periodically), `var_horizon_days`,
`enable_stress_episodes`, `chart_dpi`.

## Sample report shape

```
QQQ (ETF) — top 10 holdings, analyst-target upside

Symbol  Weight %    Price   Target  Upside %  Flags
------  --------  -------  -------  --------  -----
NVDA        7.6%   183.16   212.50    +16.0%
...
GOOGL       3.3%   201.10   225.00    +11.9%
CASH        1.2%        —        —       n/a  non-equity (moneymarket)

Blended upside (weight-rescaled over covered holdings): +12.3%
Blended analyst range (low … high): -8.1% … +34.0%

Coverage:
  Top 10 holdings represent 45.2% of QQQ; the remaining 54.8% of the fund is not analyzed.
  Holdings with usable targets cover 44.0% of the fund = 97.3% of top-10 weight.

Caveats:
  • Upside is blended sell-side analyst consensus (~12-month horizon). It is a
    screening signal, not a valuation and not investment advice.
  • Holdings are as reported by the data provider and may lag by weeks or months.
  • Target statistic: median analyst price target.
```

## Methodology

- **Blend.** Let C be the covered set — holdings with a valid, non-suspect
  upside. `blended = Σ_{i∈C}(wᵢ·uᵢ) / Σ_{i∈C}(wᵢ)`, i.e. rescaled over
  covered weight. A missing target is **never** treated as 0% upside.
- **Median over mean.** The median analyst target is preferred (robust to
  outliers); the mean is a fallback. The footer states which was used.
- **Sanity bounds.** A target/price ratio outside `[0.2, 5.0]` (stale
  post-split data, bad feeds) marks the row `!` suspect and excludes it from
  the blend — one broken row never swings the fund number.
- **Non-equity rows.** Cash, futures, bonds/CUSIPs, and fund-of-funds
  positions stay visible in the table as `n/a` and are excluded from the
  blend via the coverage rescaling. This also neutralizes leveraged/inverse,
  bond, and money-market funds naturally — their coverage collapses and the
  report says so loudly.
- **Coverage disclosure.** The report always states (a) how much of the whole
  fund the top-N rows represent, and (b) how much of that top-N weight has
  usable targets. Below 60% covered, a prominent warning marks the blended
  figure unreliable (it is still printed — you decide).
- **Duplicate share classes** (GOOG + GOOGL) are genuinely separate positions
  and are deliberately not deduped.
- **Low-confidence targets.** Holdings with fewer than 3 analysts stay in the
  blend but are flagged `†`.

## Architecture

```
fund_analyzer/
  providers/
    base.py      # Provider protocol: get_fund_type / get_holdings / get_quote
    yahoo.py     # the ONLY file importing yfinance
  core.py        # pure logic: evaluation, blend math — no I/O, no yfinance
  engine.py      # analyze_fund() facade: FundReport -> flat dict for the GUI
  report.py      # table rendering, JSON/CSV export
  cache.py       # on-disk JSON cache (holdings 24h, quotes 15min TTL)
  __main__.py    # argparse CLI
fund_gui.py      # CustomTkinter window (imports the engine facade only)
fund_gui_logic.py# stdlib-only presentation logic (no GUI imports) — unit-tested
FundAnalyzer.spec, build.bat, .github/workflows/windows-build.yml  # packaging
tests/           # fully offline: fake provider + fake engine, no display
```

The **GUI** (`fund_gui.py`) depends only on `analyze_fund()` from
`fund_analyzer/engine.py` — never on yfinance, the dataclasses, or the blend
math. Every non-widget decision (formatting, coverage %, the run-id message
protocol, CSV export) lives in `fund_gui_logic.py`, which imports nothing
beyond the standard library so the mandated GUI tests run with no display and
no CustomTkinter.

### Swapping the data provider

**Moving to a paid API later = writing one new file in `providers/`** that
satisfies the `Provider` protocol in `providers/base.py`, then constructing
it in `__main__.py` instead of `YahooProvider`. `core.py` (all the math) and
`report.py` never change; they are tested with a fake provider and zero
network.

A second upside mode (valuation-based: multiples vs history/sector) is
planned; the seam for it is the `UpsideModel` protocol in `core.py`.

## Reliability behavior

- **Rate limiting.** Fetches are sequential with a configurable pause
  (default 0.3 s). Yahoo intermittently returns 401/403/429; those are
  detected distinctly and retried with exponential backoff (1 s, 2 s, 4 s)
  before the symbol is given up with:
  *"Yahoo blocked the request — wait a minute, or `pip install -U yfinance`."*
- **Caching.** On-disk JSON under `~/.cache/fund_analyzer` (holdings 24 h,
  quotes 15 min). Re-runs are fast and gentler on Yahoo. `--no-cache`
  bypasses it entirely.
- **Partial failure.** Every per-holding fetch is isolated: a dead symbol, a
  broken `info` payload, or the network dying mid-run yields `n/a` rows and
  a completed report, never a crash.
- **Symbol punctuation.** Holdings data may report `BRK.B` while Yahoo quotes
  need `BRK-B`. The original symbol is always tried first; the dot→dash
  variant runs only after it fails (international suffixes like `RIO.L` are
  legitimate and never rewritten blindly).

## Building the Windows app

The desktop app packages into a double-click Windows executable with
PyInstaller. **PyInstaller does not cross-compile — the `.exe` must be built on
Windows.**

```bat
build.bat
```

That installs dependencies, runs the offline tests, builds from
[FundAnalyzer.spec](FundAnalyzer.spec), and zips the result to
`dist\FundAnalyzer-windows.zip`. The committed GitHub Actions workflow
([.github/workflows/windows-build.yml](.github/workflows/windows-build.yml))
does the same on a `windows-latest` runner and uploads the zip as an artifact —
push a `v*` tag or run it manually.

Output is an **onedir** bundle: `dist\FundAnalyzer\FundAnalyzer.exe` plus its
`_internal` payload. Onedir is deliberate — `--onefile` unpacks 150–300 MB of
pandas + matplotlib to a temp folder on *every* launch (5–15 s startup) and
trips more antivirus false positives. To build the single-file variant anyway,
add `--onefile` to a `pyinstaller` invocation, accepting those tradeoffs.

What the spec encodes, and why (each is a frozen-build failure mode):

- `collect_all("customtkinter")` — its JSON theme files are *data* files
  PyInstaller silently omits; without them the app crashes on theme load *only*
  when frozen.
- `collect_all("curl_cffi")` — yfinance's HTTP transport ships native binaries
  that must be collected or every request fails inside the bundle.
- Qt backends (`PyQt5/6`, `PySide2/6`) excluded so matplotlib rides on TkAgg
  only — smaller build, no stray Qt frozen in.
- `--windowed` has no stdout, so logging is routed to a rotating file under
  `%LOCALAPPDATA%\FundAnalyzer\logs` (never next to the exe — Program Files is
  read-only). Bundled assets resolve through `sys._MEIPASS`; frozen state via
  `getattr(sys, "frozen", False)`.
- An optional `assets\icon.ico` brands the window and exe; its absence is
  guarded in both the app and the spec.

### "Windows protected your PC" (SmartScreen)

The executable is **unsigned**, so on first launch Windows SmartScreen shows a
blue **"Windows protected your PC"** dialog. To run it:

1. Click **More info**.
2. Click **Run anyway**.

This is expected for any unsigned app and does not indicate malware. Suppressing
the warning outright requires an OV or (for immediate suppression) EV
code-signing certificate — those cost money and are **out of scope** here.

## Tests

```bash
python -m pytest        # entirely offline — no network, ever
```

Engine coverage: percent-vs-fraction weight normalization, weight-column alias
and numeric fallback, missing-target rescaling math (hand-computed), non-equity
exclusion, dot→dash retry, suspect-ratio exclusion, low-coverage warning,
fewer-than-10 holdings, backoff schedule, cache TTL/corruption, CLI exit codes.

GUI coverage (`tests/test_gui_logic.py`, no display/CustomTkinter needed):
input normalization, `None`-safe formatting, the coverage-% conversion
(including `top_n_weight == 0`), the low-coverage threshold at exactly 60%, CSV
export with metadata rows, and the worker→UI queue protocol including run-id
staleness dropping. An optional end-to-end smoke test
(`tests/test_gui_smoke.py`) drives a real window with a fake engine and
**self-skips without a display**.

## Caveats

1. Upside is blended sell-side analyst consensus (~12-month horizon). It is a
   screening signal, **not a valuation and not investment advice**.
2. Fund holdings are disclosed on a lag (often quarterly for mutual funds).
   Yahoo exposes no as-of date for top holdings, so assume they may lag by
   weeks or months.
3. The median analyst target is used where available, the mean otherwise; the
   report footer states which applied.
4. Top-10 holdings are a slice of the fund — for broad funds the majority of
   assets goes unanalyzed, and the coverage lines say exactly how much.
5. Non-US-listed funds are not guaranteed to work (Yahoo's holdings coverage
   is thin there); the tool fails with a clear message rather than guessing.
6. Explicit non-goals: fund-name search, valuation-based upside (future
   mode), backtesting, portfolio optimization, trading integrations.
