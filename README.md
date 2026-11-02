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

Prefer a UI? Run `python fund_webview.py` for the native desktop app (see
[Desktop app](#desktop-app-web-ui)). The CLI:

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

## Desktop app (web UI)

The primary desktop front end is a **web UI rendered in a native window** via
[pywebview](https://pywebview.flowrl.com/) — modern, responsive, and adaptive,
with dark/light themes. It uses the operating system's built-in webview (Edge
WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux), so **no Chromium
is bundled** and the packaged app stays small.

```bash
pip install -r requirements.txt   # includes pywebview + matplotlib
python fund_webview.py
```

Four-tab layout, all fed by the unchanged engine:

- **Analyze** — one search box for *any* ticker. The engine routes on what the
  ticker is: a fund/ETF gets the blended-upside analysis (coverage +
  concentration context, sortable holdings table, live upside chart with
  dispersion whiskers, Mode selector for analyst / valuation / implied-move, and
  Report / PDF export); an equity gets its per-stock report embedded inline
  (identity, transparent non-rating evaluation, checklist, peers, fundamentals,
  technicals, recent headlines), with its own HTML/PDF export. There is no
  separate stock entry point — the same box does both.
- **Compare** — weighted overlap of two funds, shared-holding table + chart.
- **History** — the blended-upside time series for any previously analyzed fund.
- **Portfolio** — mean-variance analysis / efficient frontier / CAPM betas from
  an uploaded holdings CSV.

The previous standalone **Signals** and **Screener** tabs were removed to keep
the entry point to a single search. The signal engine itself is unchanged — it
still powers the composite score inside both the fund analysis and the per-stock
evaluation; it simply no longer has its own screen. (The `screen` and `signals`
CLI subcommands remain for scripted use.)

### How the UI talks to the engine (the bridge)

The web layer adds exactly one new Python module: [fund_analyzer/api.py](fund_analyzer/api.py),
a thin JSON bridge over the engine — no analysis logic. It handles the three
things a Python↔JS boundary must get right, all unit-tested without a webview
([tests/test_api.py](tests/test_api.py)):

- **Serialization** — engine values (numpy scalars, pandas Series/DataFrame,
  datetimes, dataclasses, non-finite floats) are converted to plain JSON. A
  subtle one: `pandas.NaT` subclasses `datetime`, so it is caught *before* the
  datetime branch or its `.isoformat()` would emit the string `"NaT"`.
- **Off-thread long tasks** — analysis/screen/export run on a worker pool;
  `start_*` returns a `task_id` immediately and progress/results are pushed to
  JS through pywebview's thread-safe `evaluate_js`. A newer run on a channel
  supersedes an older one, so a slow result can never repaint over a fresh one.
- **Structured errors** — engine exceptions become `{ok:false, error, kind}`
  with the distinct Yahoo / FMP / bad-ticker messages preserved, never a silent
  bridge rejection.

The live charts use [Chart.js](https://www.chartjs.org/) **bundled locally**
(`ui/web/vendor/`, no CDN). The **report/export charts stay matplotlib base64
PNGs** — export fidelity is independent of the webview, so a report looks
identical whether opened in the app, a browser, or a PDF.

### Browser-dev workflow

Iterate on the UI in a normal browser — no webview, no rebuild:

```bash
python fund_webview.py --serve      # prints http://127.0.0.1:<port>/index.html
```

Without `window.pywebview`, the frontend falls back to a deterministic **mock
API** (`ui/web/js/api.js`) with canned data for every method, so the whole UI
(and its async/progress path) runs offline. Append `?demo=1` to auto-run an
analysis on load, or `?theme=light` to preview the light palette.

### Legacy CustomTkinter GUI (fallback)

The pre-migration CustomTkinter desktop app is kept as a fallback for machines
where the WebView2 runtime is unavailable and cannot be installed:

```bash
python -m fund_gui        # or: python fund_gui.py
```

It is unchanged: a thin layer over the same `analyze_fund()` facade, with all
display logic in the stdlib-only [fund_gui_logic.py](fund_gui_logic.py) (which
is why the offline GUI tests need neither a display nor CustomTkinter).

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

**Signals** (engine layer — no longer a UI tab; still power the composite score
in fund and stock analysis, and available via the `signals` CLI subcommand):
analyst consensus
(buy/hold/sell mix + target upside), insider Form-4 activity (noisy, lightly
weighted), institutional 13F QoQ direction (quarterly, ~45-day lag, as-of
shown), fundamentals ranked within the fund's own holdings, and optional
price-vs-200-day momentum. Fetched lazily and concurrently, cached
(grades 6h / insider 12h / 13F+fundamentals 24h), cost-governed by
`fmp_call_budget`, and persisted to the history DB (schema v2 migration is
automatic and preserves old runs). FMP is also selectable as a **targets
provider** (`"targets_providers": ["fmp", "yahoo"]`) — listing both enables a
`‡` flag when the two sources' consensus targets diverge >10% of price.

**Screener** (CLI `screen` subcommand — the UI tab was removed): screens the
deduped union of *your funds'* holdings with fund-membership context:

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

**API keys via environment (preferred for anything shared):** the app reads
`FMP_API_KEY` and `TWELVEDATA_API_KEY` from the environment (config-file values
win if both are set). Keys are never logged, never written into a report or API
response, and never bundled into frontend/desktop assets.

**Twelve Data (cross-validation + gap-fill only — never primary).** An optional
second market-data source used to (a) *gap-fill* prices where FMP/Yahoo return
nothing and (b) *cross-validate* a few high-impact figures (current price,
benchmark history) so a disagreement is **flagged**, never averaged or silently
substituted. Get a free key at <https://twelvedata.com/> and set
`TWELVEDATA_API_KEY` (or `twelvedata_api_key` in config). Its free tier is
credit-metered — **verify the current limits at <https://twelvedata.com/pricing>**
and set them in config (defaults reflect the published free tier): keys
`twelvedata_daily_credit_budget` (800 credits/day), `twelvedata_rate_limit_per_min`
(8), `twelvedata_gap_fill` (true), `enable_cross_validation` (true, single
fund/stock only — never bulk), `crossvalidate_price_tolerance` (0.01),
`crossvalidate_target_tolerance` (0.10). Twelve Data is **not** used for fund
holdings, 13F/insider, news, or analyst price targets (wrong tool); absence or
budget exhaustion changes only the confidence-line flag, never a reported number.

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

Benchmarks are chosen by the [four-layer resolver](#benchmark-resolver) — see
below. Every relative figure (beta, alpha, R², tracking error, active return,
the sensitivity table, sector comparison) consumes the **validated primary**,
and the report's rationale block prints the region/tier/style verdicts with
their sources, the chosen primary/stated/context benchmarks, the empirical-fit
table (fund vs candidates by R² and tracking error), and any flags.

## Benchmark resolver

A wrong benchmark corrupts every relative metric, so the benchmark is resolved
in four layers — each more authoritative than the last — and the final answer
is **validated against the fund's own returns** so a metadata mistake cannot
survive to the report. The resolver lives in
[fund_analyzer/benchmark.py](fund_analyzer/benchmark.py) and is pure (providers
only fetch); the data lives in two editable files.

| Layer | Source | What it does |
|---|---|---|
| **0 — Registry** | `data/benchmark_registry.json` | Known-benchmark ground truth (ticker → declared benchmark). A hit skips Layers 1–2. |
| **1 — Category** | provider category string | The fund industry's own classification, parsed to **(region, tier, style)** — region first. |
| **2 — Holdings** | portfolio | Fallback only: region from foreign-listing share, tier from weighted-median cap. |
| **3 — Empirical** | fund + candidate returns | R²/tracking-error of the fund vs a candidate pool — **validates, auto-switches within region, or flags a cross-region conflict**. |

**The rules that end the old mistakes.** Region is a mandatory axis resolved
**before** size/style — a foreign fund never touches the US size matrix (the WCM
→ EAFE bug). Active US funds map to the **Russell** family by default (IWM / IWO
/ IWF…), not S&P (the ARTSX → IJT bug); set `benchmark_family: "sp"` to swap.
There is **no silent SPY default** — an unresolved lookup falls to total market
(VTI) with a loud `UNRESOLVED` flag, never a large-cap default. A registry-
declared benchmark isn't second-guessed on a marginal same-region edge, but a
genuine cross-region mismatch (returns tracking another region) is always caught
as `METADATA_CONFLICT`. Every resolution carries a machine-readable trace and is
deterministic.

**Registry schema** (`data/benchmark_registry.json`, user-editable) — add a fund
by ticker:

```json
"ARTSX": {
  "region": "us", "tier": "small", "style": "growth",
  "stated_index": "Russell 2000", "stated_proxy": "IWM",
  "style_index": "Russell 2000 Growth", "primary_proxy": "IWO",
  "note": "Artisan Small Cap; primary Russell 2000, reported vs Russell 2000 Growth",
  "as_of": "2024-01-01"
}
```

`primary_proxy` drives the metrics (like-for-like); `stated_proxy` is shown for
the prospectus comparison; `as_of` is required because benchmarks change (WCM
moved from MSCI EAFE to ACWI ex USA in 2014).

**Flags glossary** (surfaced in the report, the GUI, and `benchmark-debug`):

| Flag | Meaning |
|---|---|
| `UNRESOLVED` | nothing resolved → total-market (VTI) fallback, never large-cap |
| `UNVALIDATED` | too little return history to validate empirically (kept metadata choice) |
| `AUTO_SWITCH` | Layer 3 switched to a better-fitting same-region candidate (inferred choices only) |
| `METADATA_CONFLICT` | fund returns track a different-region index than metadata implies |
| `PROXY_GAP` | the proxy approximates the stated index (e.g. SMID → VXF; no exact single-ETF match) |
| `UNSUPPORTED_ASSET_CLASS` | bond/allocation mandate → equity relative metrics suppressed |

**Double-check any fund in one command** (`benchmark-debug`, §5) — prints the
full trace: raw category, registry hit, region/tier/style with sources, the
candidate R²/tracking-error table, and the final choice with flags:

```bash
python -m fund_analyzer benchmark-debug ARTSX      # → IWO primary / IWM stated
python -m fund_analyzer benchmark-debug WCMIX       # → ACWX, region intl
python -m fund_analyzer benchmark-debug ARTSX --json
```

The web UI's Analyze tab has the same as a **"Why this benchmark?"** expander.

**Config keys.** `benchmark_registry_path` (custom registry), `benchmark_matrix`
(deep-merged over `data/benchmark_matrix.json`), `benchmark_family`
(`russell`|`sp`), `validation_margin` (0.03 R² to auto-switch),
`validation_min_obs` (52 weekly obs), `validation_window` (`3y`), `cap_tier_bounds`,
and `benchmarks` (manual override, highest priority — still shows the validation
table so a poor override is visible). Malformed values fall back to defaults and
log; they never crash resolution.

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
`enable_stress_episodes`, `chart_dpi`. Benchmark-resolver keys are documented
under [Benchmark resolver](#benchmark-resolver).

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

## Portfolio analysis (v6 — Markowitz / CAPM from your CSV)

Upload a CSV of your own holdings and get full mean-variance analysis: per-asset
and portfolio statistics, the efficient frontier, the minimum-variance and
tangency portfolios, CAPM betas and the Security Market Line, what-if
rebalancing, and fund look-through. **It is descriptive, not advice** — every
number is a historical-sample estimate with substantial estimation error, and
the output is framed and tested to never read as a recommendation.

```bash
python -m fund_analyzer portfolio my_holdings.csv          # summary to the terminal
python -m fund_analyzer portfolio my.csv --window 5y --no-shorts --max-weight 0.4 --out report.html
python -m fund_analyzer portfolio my.csv --save "Core"     # save; --load "Core" re-runs it
```

The web UI's **Portfolio** tab does the same with a file picker, an editable-weight
what-if, and an interactive frontier chart.

**Three CSV formats, auto-detected by columns present** (case-insensitive header
synonyms: `ticker|symbol`, `shares|quantity|qty|units`, `weight|allocation|%`,
`cost|cost_basis|price|avgcost|purchase price`, `date|purchase_date|acquired`):

| Format | Columns | Example header |
|---|---|---|
| **A** | ticker + shares | `ticker,shares` |
| **B** | ticker + weight (normalized to 100%, disclosed) | `symbol,weight` |
| **C** | ticker + shares + cost (+ date) → adds P&L | `Symbol,Quantity,Cost Basis,Purchase Date` |

Broker exports are handled: preamble/footer rows (the header is *found*, not
assumed), `$`/thousands-commas/`(parentheses)`/`%`, delimiter sniffing, a UTF-8
BOM, quoted fields, blank lines; cash lines become a risk-free weight; multiple
lots aggregate with a weighted-average cost; unresolvable tickers and shorts are
flagged (shorts excluded unless `--shorts`), never silently dropped.

**Theory (implemented literally; the propositions are the test suite).** The math
lives in the pure [fund_analyzer/mpt.py](fund_analyzer/mpt.py) (Capiński–Zastawniak
Ch. 5 numbering) and [fund_analyzer/portfolio.py](fund_analyzer/portfolio.py):
portfolio return = weighted average of **simple** returns (Prop 5.1 — false for
log returns, and a test proves the implementation uses simple), μV = m·w and
σ²V = wCwᵀ (Prop 5.8), the closed-form global MVP uC⁻¹/uC⁻¹uᵀ (Prop 5.9), the
minimum-variance line / two-fund theorem (Prop 5.10–5.11), the efficiency KKT
condition γwC = m − μu (Prop 5.12), the two-asset variance and MVP (Thm 5.2/5.5),
β = Cov(KV,KM)/σ²M (Def 5.3), and the SML μV = rF + (μM − rF)β (Thm 5.13). Named
tests (`test_prop_5_9_mvp_closed_form`, …) assert each one exactly.

**Estimation honesty (the whole point).** Historical means are shown with their
**standard error** (σ/√T) — they are noisy sample estimates, never presented
otherwise; `expected_return_mode` offers `historical` (default), `zero_excess`
(risk-only), or `custom`. The covariance is **Ledoit–Wolf shrunk** (constant-
correlation target, implemented **in-house** — not scikit-learn), with the
shrinkage intensity and condition number reported and an N > T/2 warning. The
common data window (capped by the youngest asset) and frequency are disclosed
everywhere; short-history assets are dropped/truncated/refused per
`short_history_policy`. A **resampled frontier cloud** (seeded block bootstrap)
draws how unstable the "optimal" line really is, and the tangency portfolio
carries a specific caveat that it is an error-maximizer.

**Fund look-through** decomposes each fund line into its underlying holdings and
combines them with your direct positions ("AAPL ≈ 7.2%: 1.5% direct + 3.9% via
QQQ + 1.8% via VOO"), reports true sector allocation and pairwise fund overlap,
and contrasts the line-item vs look-through effective-N — the diversification
illusion (which can cut *either* way).

**Config keys** (§11, all with safe defaults): `portfolio_freq`,
`portfolio_window`, `portfolio_min_obs`, `short_history_policy`, `allow_shorts`,
`max_weight`, `expected_return_mode`, `portfolio_market_proxy` (auto: US→VTI /
global→ACWI / intl→ACWX), `frontier_resampling` `{enabled,B,block,seed}`,
`shrinkage` `{enabled,target}`. Saved portfolios (positions + as-of) and their
value/stat snapshots persist to the History SQLite DB (schema v3).

Dependencies stay light: **scipy** (SLSQP for the constrained frontier — not
cvxpy), numpy/pandas, and the in-house Ledoit–Wolf (no scikit-learn).

## Holding detail, full holdings & return attribution (v7)

Three connected capabilities that **surface and compose** the per-holding
analytics the engine already produces — no new scoring, no forecast, no data
provider (§4). All descriptive, never a recommendation.

**Click any holding for a detail view.** In the web UI's Analyze tab every
equity row is clickable/keyboard-activatable (hover, focus ring, a `›` cue); it
opens a modal analyzing that one security — analyst view (target/upside/
dispersion/count/flags, drawn as a low–median–high bar vs price), sensitivity
(its beta to the fund AND to the benchmark with R², plus volatility — "how it
moved, not a forecast"), a price history **rebased against the fund and its
benchmark**, the holding's **contribution** to the fund's return, a fundamentals
block (only when a provider like FMP is configured — otherwise quote-level
metrics with a note), and cross-fund context ("you also hold this via QQQ, VOO —
combined exposure X%", reusing the look-through math). Opening/switching is
run-id-guarded so a slow fetch never renders a stale symbol, and each symbol is
cached for instant reopen. The detail's analyst numbers are copied **verbatim**
from the holdings row, so they can never diverge from the table (a regression
test enforces this). Headless equivalent:

```bash
python -m fund_analyzer holding NVDA --in-fund QQQ --window 1Y
```

**Full-holdings show-more.** The table shows a readable default (top ~25, or the
≥90%-weight set) with a **"Show all N holdings"** expander, always disclosing the
unanalyzed tail ("top 25 shown = 78% of fund; 312 more holdings = 22%"). Never
dumps hundreds of rows unprompted; never hides that they exist. Non-equity/cash
rows render `n/a` and are not clickable.

**Return attribution.** Which holdings drove the fund's *past* return over a
**selectable window** (`attribution_window`, default 1Y; 1M/3M/6M/YTD/1Y/3Y):

```bash
python -m fund_analyzer attribution QQQ --window 1Y
```

Contributionᵢ ≈ weightᵢ × window-returnᵢ; **top contributors AND top detractors**
(both directions — attribution, not a highlight reel), reconciled against the
fund's window return with a residual/"other" line, and shown beside each
holding's forward analyst upside so the backward-vs-forward tension is visible.

*Methodology & honesty (§2.2):* it is a **first-order approximation** — current
weights applied to window returns, because holdings-weight *history* is not
available; that is stated, not hidden. Holdings with insufficient window history
are excluded and disclosed, and the window is always shown and adjustable (the
top contributor over 1M differs from 1Y). The report's holdings table gains a
**Contribution (window)** column and a return-attribution panel; the detail view
is interactive-only.

*Compliance (§5):* strictly retrospective and descriptive — "top contributor
(past 1Y)", never "best" / "top pick" / a return prediction. Analyst targets are
third-party opinion, contribution is past performance, beta/R² carry the model
caveat, and the app-wide banned-phrase test extends to every new heading, label,
and string.

**Config keys:** `attribution_window` (1Y), `full_holdings_default_count` (25) /
`full_holdings_coverage` (0.90), `holding_detail_history_window` (1Y).

## CIO-class visual analytics (v8 — transparent, descriptive)

Three analytics inspired by institutional CIO tools, but with the two things
those tools omit: **transparency** (every plotted value traces to shown inputs;
the v3 composite is reconstructable) and **descriptive framing** (axes and
quadrants are labeled by metrics, never by verdicts — no "attractive"/"avoid"/
"proposal"). Built entirely from data the engine already fetches; the only new
call is the *benchmark ETF's* holdings through the existing issuer path.

**1. Risk / return / correlation bubble map.** Each holding plotted at x =
annualized volatility, y = realized total return over a labeled window **or**
analyst upside (a toggle that keeps backward and forward distinct, each with its
own caveat); bubble size = weight, colour = correlation to the fund (diverging
legend). Top-N by weight are drawn; the tail aggregates into one grey "other"
bubble; short-history holdings are excluded and disclosed; the fund and benchmark
appear as reference points. Clicking a bubble opens that holding's detail.

**2. Quality / risk matrix.** x = risk (volatility, or beta with a toggle),
y = **the v3 composite percentile** — the transparent, reconstructable score,
used verbatim (a regression pins matrix = v3). Quadrant gridlines at the medians;
quadrant labels are metric-only ("higher composite · lower volatility"). Without
FMP signals it degrades to the fundamentals sub-score, else hides cleanly with a
"requires signals (FMP)" note — never a fake score. Click a point for the
composite breakdown (transparency one click away).

**3. Allocation vs benchmark + active share + fees.**

```bash
python -m fund_analyzer active ARTSX
```

Active weight per holding = w_fund − w_benchmark over the union (sector-aggregated
too); **active share** = Σ|w_fund − w_benchmark| / 2 (0% = identical, 100% = no
overlap) with a plain-language read (thresholds disclosed). Expense ratios for
the fund and the benchmark ETF are shown side by side with a deterministic
**fee-drag illustration** (the fee difference compounded over 10 years on
$10,000, labeled an illustration, not a prediction). The panel is titled
"Allocation vs benchmark" — weights are *shown, never proposed*; no rebalancing
suggestion lives here (the v6 what-if is the only hypothetical-allocation
surface). Coverage is honest: a top-10-only benchmark caveats or suppresses
active share (`active_share_min_coverage`), the fund's unanalyzed tail counts as
"not comparable" (not zero), cash/non-equity are excluded with disclosure, and
both holdings as-of dates are shown.

**In the report — better than an institutional PDF, made testable.** The v4
report gains, after the sector section: an "Allocation vs benchmark" section
(active share, sector over/underweight bar, top over/underweight tables, both
as-of dates, coverage caveat), a "Costs" section (expense pairing + fee-drag +
"the fee difference is a certain, compounding cost; most other figures are
estimates"), a "Holdings: risk & return map", and a "Holdings: composite vs risk"
(only when the composite exists). The dashboard leads with active share, the
expense pairing, and the fee-drag one-liner. Every new metric is in the
provenance table with source, as-of, and formula — **active share written out as
Σ|w_fund − w_bench|/2, recomputable from the tables in the same document**. A
pinned acceptance test (§4A.6) asserts one report contains the active-share
formula, the fee pairing, a caveat in each new section, and **zero advisory
phrases** — transparency-plus-honesty as the measurable edge.

**Config keys:** `bubble_top_n` (30), `bubble_window` (defaults to
`attribution_window`), `matrix_risk_axis` (`vol`|`beta`), `active_share_min_coverage`
(0.90), `fee_drag_years` (10), `fee_drag_principal` (10000).

## Per-stock analysis report (v9 — transparent, never a stock tip)

The stock-level companion to the fund report: enter an equity ticker (or click
**Export stock report** from a holding's detail) and get a compact, exportable
HTML/PDF report for that one security.

```bash
python -m fund_analyzer stock-report NVDA                 # → NVDA_YYYY-MM-DD_stock_report.html
python -m fund_analyzer stock-report NVDA --format both --out ~/nvda   # HTML + PDF
```

In the desktop app, the **Stock** tab has a direct ticker field, and every
equity row's detail modal has an **Export stock report** button. Enter a
fund/ETF ticker and it **redirects to the fund report** instead.

**Sections (compact, 3–5 pages):**

1. **Identity** — name, base64-embedded logo (monogram fallback on a 404 —
   never a broken image, never an external URL), a neutral generated one-liner,
   and the provider blurb *only when it is banned-phrase-clean*, with a
   nominative-use note.
2. **Global Evaluation** — a transparent ~6-dimension summary (analyst,
   valuation-vs-peers, quality, risk, momentum/technical, ownership) with every
   **raw input on show**. The headline is the v3 composite **percentile among
   sector peers within coverage** — deliberately *not* a star/letter/verdict
   rating. This transparency is the differentiator versus black-box scores.
3. **Key Points** — at most six deterministic, templated bullets ordered by
   materiality (largest deviations from peer medians / benchmark first). Every
   bullet's numbers appear elsewhere in the report.
4. **Checklist + changes since last report** — factual met / not-met / n-a
   against **disclosed, configurable thresholds** ("configurable descriptive
   checks, not a scoring system or recommendation"), plus SQLite-snapshot deltas
   (target $/%, price, percentile drift, consensus-mix shift, flipped statuses).
5. **Comparison & sector** — rebased chart vs the resolved market benchmark and
   the sector ETF, beta/R²/correlation, and a peer table with a **peer-median**
   column (median over available cells, count shown; ADR peers flagged;
   selection method disclosed).
6. **Fundamentals & key figures** — the full figure list (market cap, EV, P/E
   TTM+fwd, PEG, P/B, P/S, EV/EBITDA, margins, ROE/ROA, D/E, current ratio, FCF
   yield, growth, dividend, beta, 52-week position, …), all n/a-safe;
   negative-earnings multiples show **n/a**. Plus a 5-year revenue/EPS earnings
   block and valuation-vs-own-history.
7. **Technical analysis** — SMA 50/200, RSI(14), MACD state, 12-1 momentum,
   52-week position, volatility — strictly descriptive ("trades 4% below its
   200-day average"), with the standing note that indicators describe past price.
8. **5-year history** — rebased total return vs benchmark and sector, a drawdown
   mini-chart, dividend-adjusted basis stated; short histories are truncated and
   disclosed.
9. **Dividends & ownership** — yield/payout/streak/ex-date (or an explicit
   non-payer note); insider net + institutional QoQ with their lag caveats.
10. **Provenance & glossary** — every block's source/as-of/formula, and an
    auto-generated glossary that collects a plain-language definition for *every
    metric the report actually shows* (two-way synced — no orphans either way).

**Consistency guarantee:** the report's target, upside, beta, and composite for
a symbol equal the holding-detail and fund-table values for the same symbol —
they come from the same quote, the same `analytics.regress`, and the same
`core.score_holdings`.

**Without an FMP key** the report degrades gracefully: Yahoo price and analyst
targets stay intact, the FMP-only blocks (profile, peers, earnings, extended
fundamentals, insider/institutional) show a "requires a data provider" note, and
**nothing is fabricated**.

**Config keys (`stock_checklist`):** `min_analysts` (5), `min_roe` (0.10),
`max_debt_equity` (1.0), `max_dispersion` (0.30), `min_revenue_growth` (0.0),
`min_eps` (0.0). `min_*` criteria use ≥, `max_*` use ≤, the strict-positivity
checks (earnings, growth, price vs 200-day) use >; the comparator is shown next
to each threshold on the page.

**Compliance:** the Global Evaluation is never a rating; the checklist never says
buy/sell; the report states no price target of its own and makes no prediction.
A banned-phrase test runs over the full rendered document (exempting only the
fixed advice-*negating* disclaimer/checklist boilerplate).

## Portfolio turnover & weight drift (v10 — manager action vs the market)

How much a fund's holdings and weights change over time — **turnover** (manager
trading activity) and **weight drift** (how position sizes shift). Deliberately
never called "holdings volatility", which would collide with the price
volatility already in the report.

```bash
python -m fund_analyzer turnover QQQ        # reported ratio + snapshot-derived metrics + interval table
```

In the app it appears on the Analyze tab under **Holdings changes & turnover**
(after Allocation vs benchmark), and the History tab carries the turnover
series. The report gains the same section, one executive-dashboard line, and a
deterministic conclusion sentence.

**The core rule: a weight change is not a trade.** If a holding's price doubles,
its weight rises with zero manager action. So between two snapshots every weight
change is split into:

- **Passive drift** — the weight a holding *would* have had if the manager did
  nothing: grow each prior weight by that holding's own total return over the
  interval, then renormalize across the prior set (the no-trade counterfactual).
- **Active change** — actual weight minus that no-trade weight: the manager's
  footprint. Entries and exits are pure active change by construction.

**Active turnover ≈ ½·Σ|active changeᵢ|** (halved so trimming one holding to fund
another counts once). A fund whose prices swing but whose manager does nothing
reads as **~0% active turnover** with positive passive drift — the headline
correctness property, pinned by a test.

**Three tiers, degrading honestly:**

1. **Reported ratio** (works on the first run) — the fund's disclosed annual
   turnover via `get_fund_meta`, with its as-of and a plain-language read ("100%
   ≈ replacing the entire portfolio once per year"). Missing → "not reported",
   never 0.
2. **Snapshot-derived** (grows over time) — the decomposition between consecutive
   stored snapshots: annualized active turnover (×365/Δdays, always **labeled**
   with its interval), passive drift beside it, entries/exits (names + weight),
   top active increases/decreases, holdings-count and HHI/effective-N deltas, and
   a stability measure (share of prior weight still held). Intervals shorter than
   `turnover_min_interval_days` are skipped with a reason; snapshots of different
   depth (top-10 vs full holdings) are skipped, or — with
   `turnover_require_same_depth=false` — restricted to the overlapping set with
   entries/exits suppressed, so a **depth change alone never fabricates
   turnover**. Endpoints are the **holdings as-of** dates, not run timestamps.
   Holdings lacking interval price data go to a disclosed **unattributable**
   bucket, never silently counted as active.
3. **Insufficient history** (the honest default) — fewer than two comparable
   snapshots shows Tier 1 plus "no holdings history on record yet — this section
   populates as you analyze this fund over time; the first comparison needs two
   runs at least N days apart." Never an empty chart, a zero, or an implied
   "no change".

**Accumulation caveat:** Tier 2 is only as good as what has been banked — it
populates as you re-analyze a fund over time. Every analyze run stores holdings,
weights, the holdings as-of date, and the depth (schema v5).

**Framing:** turnover is a fact; its cost implication ("higher turnover generally
implies higher trading costs and, in taxable accounts, more taxable events") is
stated neutrally in the glossary, never as a judgment. The report never labels a
fund "over-trading" or "churning".

**Config keys:** `turnover_min_interval_days` (20), `turnover_annualize` (true),
`turnover_top_moves` (10), `weight_history_top_n` (8),
`turnover_require_same_depth` (true).

**Eventual upgrade path (non-goal here):** true quarterly history via SEC N-PORT
parsing — out of scope, as in prior specs.

## Stock-report presentation & recent headlines (v11)

Two changes to the per-stock report: how it presents what it already computed,
and one new, deliberately narrow data feature. The analytics are unchanged.

### Page-1 hierarchy

The first page now answers, in order: what this company is (identity header with
a styled monogram when no logo is available), what it costs (**price** and the
close-to-close **day move**, dated to the close it came from), what analysts
think (**target**, **upside**, **coverage count**), what changed since the last
run, and a **confidence line**. The standing disclaimer follows that band rather
than preceding it — it is still on page 1 and still verbatim, but it no longer
pushes every fact below a hundred words of boilerplate.

The confidence line is the stock counterpart of the fund report's
(`data_quality.assess_stock`): analyst coverage, how much of the fundamentals
table the provider actually disclosed, how many comparable peers backed the
medians, and whether the benchmark explains the security's moves at all. It
states facts, never a grade, and is styled as a designed element with a warning
treatment when any fact is weak.

### No n/a walls

A block whose cells are mostly empty no longer renders its skeleton full of
dashes. `report/collapse.py` counts what is present and returns one of three
verdicts:

* **render** — enough data, draw it normally;
* **collapse** — a minority present: replace the grid with **one line that still
  carries the facts that exist** ("the provider supplies 4 of 23 key figures, so
  the table is replaced by the figures that exist: Market cap $1.18B · Net margin
  5.8% · …");
* **omit** — nothing at all: drop the block and leave a single note.

The same rule collapses the peer table ("Only 1 peer with comparable data; 2 of
14 cells populated"), drops empty relationship cards, suppresses `n/a (n=0)`
medians, and blanks a checklist comparator whose threshold is itself unavailable
(the old renderer printed `> n/a`). Degraded mode reads as designed rather than
broken.

### One formatting module, one chart language

`fund_analyzer/format.py` is now the only place a number becomes text.
Previously `_pct`/`_num`/`_mult`/`_money` were copy-pasted into four modules and
had drifted — the checklist's copy rendered a $3.28T market cap as `$3280.00B`.
Conventions are fixed per *metric type*: prices always carry two decimals so a
column aligns on its point, aggregates compact to `$3.28T`, percents are signed
where signs matter, and every negative uses the typographic minus with the sign
outside the currency symbol (`−$5.70M`, not `$-5.70M`). Missing is always `n/a`,
never `0`.

`report/chartstyle.py` holds the palette, the type scale and the figure
plumbing; `report/charts.py` draws through it. Every figure carries a title and
a **subtitle band** naming its source, window and as-of — previously the source
sat in a 6.5pt figure footer that scaled down to roughly 5pt on paper.

### PDF pagination

The document now has **no forced page breaks**; every break is decided by what
fits. Headings are bound to the figure beneath them so an `<h2>` cannot be
stranded at the foot of a page, charts are height-capped so two or three share a
page instead of each claiming most of one, and the `@page` rule supplies a
running header (security name and ticker) and `Page N of M` on every page.

### Recent headlines (third-party)

A headlines section in the stock report and the holding-detail view — **not** in
the fund report.

**What is displayed:** the headline verbatim, the publisher's name, the
publication timestamp, and a link to the publisher's page. That is the entire
feature. No article text is reproduced, no provider summary is carried (the safe
amount is zero, and zero is a rule a test can enforce), and no article page is
ever fetched or scraped — only the provider's index endpoint is called. The
section adds **no interpretation**: no sentiment, no scoring, no causal
narration, and no selection beyond recency. It is labeled "Recent headlines
(third-party)" and shows the fetch time.

**Sources:** FMP stock-news → yfinance `.news` → an explicit "unavailable" line.
Items are filtered to the configured window, de-duplicated by link (ignoring
tracking parameters) and by near-identical title, ordered newest-first and
capped. Undated items are kept and sort last — an undated headline cannot be
proven stale, and dropping it silently would hide a story the provider returned.

**Self-containment.** The report still loads nothing from the network: zero
external `img`/`script`/`link` sources and no CSS `url()`, anywhere. The one
permitted external reference is a *navigational* `<a href>` **inside the news
block**, carrying `rel="noopener noreferrer"`. `report.pdf.assert_offline`
enforces both directions — no loaded resource anywhere, and no external anchor
outside the news block. The links survive into the PDF as clickable annotations.

**Determinism.** News is genuinely time-varying, so a report bakes in the
headlines as of its generation time and shows that time. The determinism test
runs with a fixture news provider and still requires byte-equality modulo the
timestamp; everything outside this one section remains reproducible.

**Config keys:** `section_min_data_ratio` (0.4), `enable_news` (true),
`news_count` (8), `news_window_days` (30), `news_ttl_minutes` (45).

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

The primary spec freezes the **web UI** (`fund_webview.py`). The single exe is
**dual-mode**: a double-click opens the native window, while a bare-word
subcommand runs the engine CLI (`FundAnalyzer.exe report SPY --format pdf`) —
which is how the clean-Windows CI proves the bundled PDF runtime works.

What the spec encodes, and why (each is a frozen-build failure mode):

- `collect_all("webview")` + `collect_submodules("webview")` — pywebview ships
  per-platform backends and, on Windows, the `Microsoft.Web.WebView2` loader
  assemblies as *data/binaries* PyInstaller omits; without them the frozen app
  can't create a window. Its runtime deps (`bottle`, `proxy_tools`, and on
  Windows `pythonnet`/`clr`) are named as hidden imports.
- The **web assets** (`ui/web/`: index.html, css, js, and the local Chart.js)
  ship as data files and resolve at runtime through `sys._MEIPASS`
  (`fund_webview.asset_dir()`). Chart.js is bundled — nothing is fetched from a
  CDN, so the UI renders fully offline.
- `collect_all("curl_cffi")` — yfinance's HTTP transport ships native binaries
  that must be collected or every request fails inside the bundle.
- `collect_all("customtkinter")` — its JSON theme files are *data* files
  PyInstaller silently omits; kept so the legacy GUI still freezes cleanly.
- `collect_all("weasyprint")` + the GTK runtime DLLs (`GTK_RUNTIME_BIN`) —
  WeasyPrint's PDF rendering needs native GTK/Pango/Cairo libs not in the wheel.
- Qt backends (`PyQt5/6`, `PySide2/6`) excluded so matplotlib rides on TkAgg /
  Agg only (the report/export PNGs) — smaller build, no stray Qt frozen in.
- Bundled assets resolve through `sys._MEIPASS`; frozen state via
  `getattr(sys, "frozen", False)`. An optional `assets\icon.ico` brands the
  window and exe; its absence is guarded in both the app and the spec.

### WebView2 runtime and the honest fallback

The Windows build renders through the **Edge WebView2 runtime**, which ships on
Windows 11 and most updated Windows 10 machines — so most users need nothing
extra. If it is genuinely missing, pywebview raises at startup; the app catches
it and shows an actionable dialog pointing to the free
[Evergreen bootstrapper](https://developer.microsoft.com/microsoft-edge/webview2/)
(~2 MB), rather than dying opaquely.

For machines where WebView2 cannot be installed at all, the **legacy
CustomTkinter GUI** is the fallback — it has no webview dependency. Build it
from its own spec:

```bat
pyinstaller --noconfirm FundAnalyzerClassic.spec
```

That produces `dist\FundAnalyzerClassic\FundAnalyzerClassic.exe`. From source,
the fallback is simply `python -m fund_gui`.

**CI gates the render, not just the packaging.** After building, the workflow
runs `FundAnalyzer.exe --selfcheck`: it opens a hidden WebView2 window against
the bundled assets, waits for load, and evaluates JS to confirm the title
resolved, the local Chart.js loaded, and the app shell booted. That proves a
clean box with only the WebView2 runtime actually *renders* the frozen bundle —
not merely that the files were packaged.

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

Benchmark-resolver coverage (`tests/test_benchmarks.py`, offline, synthetic
returns): the named ARTSX → IWO/IWM and WCM → ACWX regressions (never SPY, US
matrix untouched for intl per the trace); the category parser across all nine US
boxes, SMID, Foreign V/B/G, Diversified EM, World, sector names, Equal Weight,
and case/space/slash variants; every researched matrix cell (Russell default and
`sp` override); SMID → VXF with `PROXY_GAP`; unresolved → VTI + `UNRESOLVED`
(SPY asserted absent); bond → `UNSUPPORTED_ASSET_CLASS`; the Layer-3 validator's
validate / auto-switch / cross-region-conflict / margin-boundary /
insufficient-history paths; precedence (manual > registry > category > holdings);
key normalization; determinism of choice and trace; and trace-schema completeness.

GUI coverage (`tests/test_gui_logic.py`, no display/CustomTkinter needed):
input normalization, `None`-safe formatting, the coverage-% conversion
(including `top_n_weight == 0`), the low-coverage threshold at exactly 60%, CSV
export with metadata rows, and the worker→UI queue protocol including run-id
staleness dropping. An optional end-to-end smoke test
(`tests/test_gui_smoke.py`) drives a real window with a fake engine and
**self-skips without a display**.

Web-bridge coverage (`tests/test_api.py`, no webview imported): the serializer
round-trips (numpy/pandas/datetime/dataclass → JSON, `NaT` → null, non-finite
→ null), run-id supersession, the error boundary preserving each Yahoo/FMP/
bad-ticker `kind`, the async task handle + progress/done/error push protocol
against a fake engine, and config get/set. The pure frontend logic (formatters,
sorting, screener predicate) is tested with Node's built-in runner — no npm:

```bash
node --test "tests/js/*.test.mjs"
```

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
