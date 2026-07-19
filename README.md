# fund_analyzer

Blend sell-side analyst price-target upside across a fund's top holdings.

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
