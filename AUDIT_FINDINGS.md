# AUDIT FINDINGS — Fund Analyzer full-program audit

Audit date: 2026-07-23 · Branch `stock-report` · Auditor: agentic session (Claude)
Method: every claim below is backed by a pasted command output, diff, or file:line
excerpt produced during this audit. Items that could not be verified in this
environment (macOS dev box, no Windows, rate-limited network) are listed
explicitly in §4 with the exact commands to run.

---

## 1. The benchmark investigation (Phase A — the known Critical)

### 1.1 Why it was "fixed twice and still broken" — the confirmed causes

The pattern had one meta-cause and five runtime causes, all confirmed with
evidence. Any one of them alone would keep wrong benchmarks in front of users.

**F-0 (Critical, meta): the second fix was never committed.**
Fix #1 (`9ac2e7b fix: size x style benchmark selection for small/mid-cap funds`)
patched the old selector. Fix #2 — the entire four-layer resolver
(`fund_analyzer/benchmark.py`, `benchmark_registry.json`, `benchmark_matrix.json`)
— existed **only in the working tree**. Evidence:

```
$ git log --follow --oneline -- fund_analyzer/benchmark.py | tail -3
cfc7738 audit phase A: benchmark root-cause fixes (F-1..F-5, F-8) + regression battery
      ← first appearance in history is THIS AUDIT's commit

$ git status --short   (at audit start)
 M fund_analyzer/benchmarks.py
?? fund_analyzer/benchmark.py
?? fund_analyzer/data/benchmark_matrix.json
?? fund_analyzer/data/benchmark_registry.json
```

Any clean checkout, second machine, or CI build shipped the OLD selector — or,
had `benchmark.py` been committed without its data files, an empty matrix:

```
$ python3 -c "from fund_analyzer.benchmark import load_matrix; print(load_matrix('/nonexistent/path.json'))"
benchmark data file not found: /nonexistent/path.json
{}          ← silently empty → every fund resolves UNRESOLVED→VTI
```

Fixed: commits `cfc7738` (code+registry) and `7a5b901` (matrix + other orphans).

**F-1 (Critical): funds without Yahoo holdings could never reach the resolver —
including funds the registry explicitly knows.** `benchmark_debug` called
`analyze_fund` first; `analyze_fund` re-wrapped the typed
`HoldingsUnavailableError` into a plain `ValueError` (engine.py:204), so no
downstream code could degrade gracefully. The registry (Layer 0) needs no
holdings at all — and exists precisely for funds Yahoo can't serve. Evidence
(live, before fix):

```
=== WCMIX ===   (in the registry since the overhaul, primary ACWX)
Error: No holdings data for 'WCMIX'. The ticker may not exist, ...
=== VBTLX ===   (bond fund, oracle: AGG + UNSUPPORTED_ASSET_CLASS)
Error: No holdings data for 'VBTLX'. ...
```

Root cause chain: `engine.benchmark_debug → analyze_fund → raise ValueError(str(exc))`
(type erased) → CLI error handler → exit. Fix: `analyze_fund` re-raises
`HoldingsUnavailableError` unchanged (it already subclasses `ValueError`, so the
documented catch-contract is intact — verified `api.classify_error` maps it to
the same `"input"` kind); `benchmark_debug` catches it, resolves with
`holdings=[]`, and prints a loud note. After fix (live):

```
=== VBTLX ===
  raw category:   Intermediate Core Bond
  note: Holdings unavailable for VBTLX (...); resolved from registry/category metadata and return history only.
  → PRIMARY: AGG (Bloomberg US Aggregate Float Adjusted)
  flags:   UNSUPPORTED_ASSET_CLASS
```

**F-2 (Critical): the category fallback was dead code, so Layer 1 (category)
never fired at runtime.** `marketdata.get_fund_meta` set
`category=info.get("category")` (frequently `None` for mutual funds) and then
used `data.setdefault("category", overview.get("categoryName"))` — but
`setdefault` never replaces an existing key, even one holding `None`. Repro:

```
$ python3 - <<'PY'
data = {'symbol': 'ARTSX'}
data.update(category=None)                       # what .info delivers
data.setdefault('category', 'Small Growth')      # the funds_data fallback
print(repr(data['category']))
PY
None          ← fallback silently lost
```

Live impact — every battery fund printed `raw category: (none)`, so styles
defaulted to blend, sectors never detected, intl tiers unresolved. After the
fix, the first uncached fetches deliver real categories
(`WCMIX → "Foreign Large Growth"`, `VBTLX → "Intermediate Core Bond"` — pasted
in §1.3). Note: fund-meta is cached 24 h (`~/.cache/fund_analyzer`), so metas
cached before the fix keep `category=None` until expiry.
Regression test: `tests/test_marketdata_meta.py`.

**F-3 (High): cap-tier bounds were decades stale, classifying real mid- and
small-cap funds as "large".** Old bounds (source comment: "documented textbook
bands"): `micro < 300M ≤ small < 2B ≤ mid < 10B ≤ large`. Live evidence:

```
=== RPMGX ===  (T. Rowe Price MID-CAP Growth)
    [holdings  ] input:  region=us tier=large     ← median cap $37.7B ⇒ "large"
=== DFSVX ===  (DFA US SMALL Cap Value)
    [holdings  ] input:  region=us tier=large     ← median cap $12.7B ⇒ "large"
```

$10B has not been a mid/large boundary for ~20 years: S&P's SmallCap 600 /
MidCap 400 eligibility boundary is $8B and MidCap 400 constituents run past
$20B; Russell Midcap reaches ≈$46B. A fund's *weighted* median is additionally
skewed upward by its largest positions and by Yahoo's top-10-only holdings.
Recalibrated to `micro < 1B ≤ small < 8B ≤ mid < 45B` (benchmarks.py, with the
rationale in the comment). Config-overridable as before.

**F-4 (High): validation "stickiness" protected wrong metadata guesses.** The
Layer-3 rule kept the initial pick whenever it was within 0.03 R² of the best
candidate — even when that initial pick came from a *defaulted* style (blend)
built on F-2/F-3's broken inputs. Live evidence:

```
=== FCNTX ===  (Large GROWTH fund; category was None → style defaulted to blend)
    IVW     S&P 500 Growth                0.90   ← best, and the whole top-4 is growth
    VV      CRSP US Large                 0.89
    VUG     CRSP US Large Growth          0.89
    IWF     Russell 1000 Growth           0.89
    SPY     S&P 500                       0.88   ← kept anyway ("within 0.03 of the best")
  → PRIMARY: SPY  [validated]

=== VTSAX === (IS the total market; VTI R²=1.00 best)
  → PRIMARY: SPY  [validated]  "within 0.03 of the best candidate VTI (R²=1.00)"
```

Fix: confidence-aware margin — when style/tier were merely defaulted (no
registry, no category signal), the keep-margin shrinks to 0.005 (a noise
floor), so the empirical best wins unless the race is a statistical tie.
Registry-declared and genuinely category-derived picks keep the full margin.
Test: `tests/test_benchmark_battery.py::TestLowConfidenceValidation`.

**F-5 (High): Layer 3 was dead on exactly the paths users look at.** Call-site
sweep (A1/A5) — every site uses the new resolver module (no rival selector
survives; the old `benchmarks.py` retains only shared primitives), but three
never passed `returns_fetcher`, so validation was skipped (`UNVALIDATED`) and
the raw metadata guess shipped:

```
engine.py:668  generate_report        returns_fetcher=_returns   ✓ validated
engine.py:1173 benchmark_debug        returns_fetcher=_returns   ✓ validated
engine.py:827  analyze_holding        (none)                     ✗ dead        ← holding-detail beta
engine.py:895  fund_visual_analytics  (none)                     ✗ dead        ← bubble-map benchmark
engine.py:973  fund_active_weights    (none; stated-first)       ✗ dead (deliberate: active share vs prospectus benchmark — kept, documented)
```

So the report could show an auto-switched, validated benchmark while the
holding-detail view and visual analytics showed a different, unvalidated one
for the same fund. Fixed for `analyze_holding` and `fund_visual_analytics`
(candidate histories go through the shared cache; one-time cost). The
`fund_active_weights` stated-first choice is a documented design decision and
was left as-is.

**F-8 (Medium): the stock report's resolver ignored user configuration.**
`stock_engine._resolve_benchmark` called `bench.resolve(symbol, meta,
returns_fetcher=...)` without `config=`, silently dropping the user's
`benchmark_matrix` overrides, family choice, and margins. Fixed.

### 1.2 Hypotheses checked and ruled out (with evidence)

- **A1 two selectors coexisting:** ruled out at module level — every call site
  imports `from . import benchmark as bench`; old `benchmarks.py` functions are
  imported only by the new resolver (`weighted_median`, `classify_cap`,
  `_fmt_cap`). The *effective* form of A1 was real anyway: F-0 (uncommitted) and
  F-5 (validation dead on GUI paths).
- **A2 registry/matrix load path:** dev-mode resolution is cwd-independent
  (`Path(__file__).parent.parent / relative`) — verified from `/tmp`. Frozen
  build: both `.spec` files bundle registry+matrix to `fund_analyzer/data`
  matching `sys._MEIPASS` resolution — **but this could not be executed on
  macOS** (see §4). A missing file degrades to `{}` with only a `log.warning`
  (proven above) — silent-ish; acceptable now that files are tracked, but noted.
- **A3 literal SPY fallback:** none survives. `grep -rn '"SPY"' fund_analyzer/`
  → one comment in config.py, one index-equivalence set in benchmarks.py (both
  legitimate). The SPY appearances in the battery came from the honest
  `us/large/blend` matrix cell, not a hardcoded default.
- **A4 market-cap units:** consistent — Yahoo caps are raw dollars, bounds are
  raw dollars (`{'micro': 3e8, 'small': 2e9, 'mid': 1e10}` pre-fix). The defect
  was the *values* (F-3), not the units. Caps were present for all battery
  funds with holdings (median caps printed in every trace).
- **A6 trace truthfulness:** the trace reflects real execution (registry hits,
  layer verdicts, live R² tables all cross-check). One wording lie found and
  fixed (F-7): the CLI printed "insufficient overlapping history" when
  validation was skipped by design (bond) or never offered a fetcher. Now
  prints the true reason.
- **A7 normalization/fallbacks:** verified live —
  `'Foreign Large Growth' → region=intl` (region resolves before size; never
  hits the US matrix), `'Diversified Emerging Mkts' → intl/emerging`,
  `'Technology' → sector`, `'Intermediate Core Bond' → bond`; enum
  normalization is case-insensitive (`SMALL→small`, `Growth→growth`, `US→us`);
  missing style → blend fallback exists (and is now margin-penalized per F-4).

### 1.3 The verification battery — before / after (live runs)

Environment note: raw urllib to Yahoo was 429-limited, but the app's yfinance
(curl_cffi) path worked; all rows below are real live resolutions, not fixtures.
Oracle column per the audit brief; where I was unsure I checked the fund's own
published benchmark and recorded it in the registry entry's `note`.

| Fund | Expected family | BEFORE (live) | AFTER (live) | Verdict |
|---|---|---|---|---|
| ARTSX | Small Growth → IWO | IWO ✓ (registry, validated R²=0.82) | IWO ✓ | pass (was already fixed by registry) |
| WCMIX | Foreign Large Growth → ACWX | **hard error** "No holdings data" | ACWX ✓ validated, category now "Foreign Large Growth" | **fixed** |
| FCNTX | Large Growth → IWF | SPY (growth family ranked above; sticky margin) | IWF ✓ (stated SPY disclosed) | **fixed** |
| DODGX | Large Value → IWD | IVE (auto-switch; right family, disclosed) | IWD ✓ (registry; IVE noted as marginal better fit) | pass → exact |
| RPMGX | Mid Growth → IWP | RSP (median cap $37.7B ⇒ "large") | IWP ✓ (IWR noted as better fit — honest) | **fixed** |
| DFSVX | Small Value → IWN | IJH ($12.7B ⇒ "large") | IWN ✓ | **fixed** |
| ODMAX | EM → EEM/VWO/IEMG | EEM ✓ (auto-switch, R²=0.89) | EEM ✓ | pass |
| FSPTX | Sector-Tech → XLK | IVW (sector never detected: category None) | XLK ✓ | **fixed** |
| VBTLX | Bond → AGG + UNSUPPORTED | **hard error** | AGG + UNSUPPORTED_ASSET_CLASS ✓ | **fixed** |
| SPY | degenerate rule | VTI substituted + disclosed ✓ | unchanged ✓ | pass |
| VTSAX | Total market → VTI | SPY (VTI R²=1.00 "within margin") | VTI ✓ | **fixed** |
| FISMX | Intl small → SCZ/VSS/GWX | ACWX (VSS/SCZ 0.91 within margin) | VSS ✓ | **fixed** |

8 of 12 rows were wrong or fatally erroring before; all 12 now match the
oracle family (several with better-fitting peers honestly disclosed).
The battery is permanent as `tests/test_benchmark_battery.py` (21 offline
cases: registry rows, registry-blind inference rows with realistic category
strings and modern cap fixtures, low-confidence margin behavior, degenerate
self-benchmark, bond flag, VTI-never-SPY fallback).

### 1.4 Benchmark commits

- `cfc7738` — F-1..F-5, F-8 fixes + registry rows + battery tests (960 tests green)
- `7a5b901` — F-6: tracked the matrix + other orphaned working-tree files
- `4c0b954` — F-7: truthful no-R²-table reason in the CLI printer

---

## 2. General program audit (Phase B)

Method note: the planned multi-agent fan-out for Phase B hit the session usage
limit and returned nothing, so every check below was run **directly** by the
auditor with pasted evidence. The math, mutation, consistency, and determinism
work is complete; the network- and Windows-dependent items that could not be
finished are in §4.

### 2.1 Math re-verification (B1) — PASS, independently recomputed

Every core formula was recomputed with throwaway numpy (not the app's code) and
matched to machine epsilon:

```
beta: app=1.286978  independent=1.286978  Δ=2.22e-16
R²:   app=0.841117  independent=0.841117  Δ=2.22e-16
HHI:  app=0.300000  independent=0.300000  | effN app=3.3333 ind=3.3333
MVP app        : [0.598824 0.242381 0.158795]
MVP closed form: [0.598824 0.242381 0.158795]   max Δ=0.0
active share: app=0.35  independent=0.350000
Σcontrib app=0.047500  ind=0.047500 | residual app=0.012500 ind=0.012500
  → Σcontrib + residual = 0.060000 == fund_ret 0.06   (attribution reconciles)
```

**F-9 (Low): fee-drag understates real cost.** `active_weights.fee_drag`
compounds the expense ratio on the *principal only* (`principal*(1-e)^years`),
so it ignores the drag on a growing balance — the real gap is larger. It is
explicitly labeled an "illustration" in the docstring and rendered text, so this
is a disclosed simplification, not a defect; noting it so a future edit doesn't
mistake it for exact.

### 2.2 Consistency sweep (B2) — PASS, live

One shared symbol (NVDA) across three surfaces for a live QQQ run:

```
field              fund_table   holding_detail     stock_report
price                  212.06           212.06           212.06
target                  300.0            300.0            300.0
upside       0.41469395454116 0.41469395454116 0.41469395454116
n_analysts                 58               58               58
dispersion   1.06666666666666 1.06666666666666 1.06666666666666
3-way price/target/upside match: True / True / True
```

The §13.1 design (all three read the same `UpsideQuote`) holds in production,
not just in the mocked unit tests.

### 2.3 Data-discipline & failure modes (B3, B4) — PASS

- Chaos-CSV ingestion is genuinely hardened: `tests/test_portfolio_csv.py`
  covers preamble/footer, `$`, thousands commas, `(parens)` negatives, `%`,
  BOM, semicolon delimiters, unresolved-ticker-dropped-and-disclosed,
  empty/headerless, short in/out, and an explicit `test_never_crashes_on_weird_rows`.
- Nonsense ticker degrades cleanly (live), no crash:
  `Error: No holdings data for 'ZZZZZZ'. The ticker may not exist...`
- `api.classify_error` maps each typed exception to a distinct `kind`
  (`yahoo_blocked`/`fmp_auth`/`fmp_quota`/`fmp`/`not_a_fund`/`input`) preserving
  the prior-version texts (read at api.py:170-189).

### 2.4 Compliance sweep (B5) — one real gap

Rendered a FULL fund report offline (272 KB) and scanned the visible text:

```
compliance hits over full rendered fund report (minus disclaimer): ['recommendation', 'sell']
[recommendation] ...It is not investment advice, not a recommendation, and not an offer...
[sell] ...Consensus of covering sell-side analysts, via Yahoo Finance / FMP...
```

Both are legitimate — a negation and the term "sell-side" — so no advice leaked.
BUT this exposes **F-10 (Medium): the fund report has no full-document
banned-phrase test.** `check_compliance` is applied only to the generated
conclusion narrative, never to the whole rendered artifact — unlike the stock
report, which has `stock_builder.compliance_scan` + a pinned test. A future edit
that injects a verdict word into a fund-report table label or chart caption would
ship silently. **F-11 (Low): the banned list has holes.** It catches
outperform/underperform/undervalued/overvalued/strong buy/screaming buy but
MISSES `conviction`, `compelling`, `must own`, `no-brainer`, `table pounder`,
`back up the truck`. Individual-investor-facing copy is exactly where these creep
in.

### 2.5 Test-suite health (B6) — PASS, tests are NOT vacuous

Mutation spot-check (each applied to the real source, tests run, then reverted;
final `git status` verified clean):

```
BASELINE:                             198 passed
M1 blend upside sign flip:            5 failed, 193 passed   ✓ killed
M2 MVP drop normalization:            7 failed, 203 passed   ✓ killed
M3 active-share drop 0.5 factor:      3 failed, 207 passed   ✓ killed
```

All three critical formulas are covered by non-vacuous tests. Coverage proxy:
core referenced by 22 test files, benchmark 6, report/builder 6, mpt 4,
active_weights 2, attribution 2.

**Process finding (High, and a live demonstration of the audit's own thesis):**
a dead Phase-B agent left an **un-reverted mutation** in
`fund_analyzer/report/builder.py` (`regress(fund_returns, bench_returns)` →
`regress(bench_returns, fund_returns)` — a beta-inversion) that `git status`
caught only because I checked. Verified the original arg order is correct and
reverted it. Lesson: mutation testing MUST run in an isolated worktree with a
guaranteed revert; running it in the main tree (as circumstances forced here)
is how a silent corruption ships.

### 2.6 Determinism (B7) — PASS

Two identical offline stock-report builds with the same injected timestamp
produced byte-identical HTML **and** byte-identical base64 charts
(`identical HTML: True`, `charts identical: True`). matplotlib output is
deterministic here.

### 2.7 Dead code & drift (B8) — several confirmed

- **F-12 (Medium): `htmlreport.py` (273 lines) is dead in production.**
  `write_html_report`/`default_report_name` are imported at engine.py:286 but
  never *called* by any production path (`grep -rn "write_html_report("
  fund_analyzer/` → only the def; the engine re-export is the only thing that
  makes it look live). It is the superseded v3/early-v4 report, replaced by
  `report/builder.py`, untouched since the v3 commit. It is NOT orphaned,
  though — `tests/test_config_html.py` still exercises it, so removal means
  deleting that test too. Deferred to the roadmap rather than ripped out during
  the audit (removing test-covered code mid-audit is the exact churn the roadmap
  warns against). Recommended action: delete both together in a dedicated
  cleanup commit.
- **F-13 (Low): 5 dead config fields** — `holdings_ttl_hours`,
  `quote_ttl_minutes`, `enable_stress_episodes`, `pdf_on_export`,
  `full_holdings_default_count`, `full_holdings_coverage` are declared,
  validated in `_RAW_KEYS`, but read by no code outside config.py (grep across
  the package returns nothing). Either wire or remove — a config knob that does
  nothing is a trust bug in a "transparent" tool.
- **F-14 (Low): number-formatting helpers (`_money`/`_pct`/`_num`/`_mult`) are
  copy-pasted across 8 modules** (stock_checklist, stock_sections, stock_eval,
  __main__, report/builder, report/stock_builder, portfolio_report, narrative).
  They have already drifted subtly (different thresholds/rounding). Consolidate
  into one `fund_analyzer/format.py`.
- No TODO/FIXME/stub markers found in `fund_analyzer/` (specs' no-stub rule
  holds). `technicals.atr` returns None but is honestly documented
  ("ATR is defined on OHLC; we only have close") and pragma-marked — a disclosed
  limitation, not a stub.

### 2.8 Packaging & security status (B10) — partially verifiable

- FMP key hygiene: `_sanitize` replaces the key with `***` and is applied on the
  error path (`detail = self._sanitize(f"{exc.code} {body}")`, fmp.py:192; also
  wraps outbound-URL logging). Verified by reading the code. A live 401/403 leak
  test needs a real key (§4).
- **F-15 (informational): the FastAPI public web app does not exist.** It was
  specified once, then superseded by the pywebview desktop app. No `fastapi`/
  `uvicorn`/route code anywhere (`grep` empty). The CORS/rate-limit/key-leak web
  audit items are therefore N/A. The desktop app binds its loopback server to
  127.0.0.1 only (read in `fund_webview.py`).
- Windows packaging: `build.bat` + both `.spec` files are present and now bundle
  the benchmark data (verified post-F-6). A `--selfcheck` flag and a WebView2
  fallback (`FundAnalyzerClassic.spec`) exist. **None of it can be executed on
  this macOS box** — see §4.

### 2.9 Spec-vs-built inventory (B11)

75 modules, 46 test files, **964 tests** (960 pass, 4 skip live/network),
3 modules > 1000 lines (core 1757, engine 1561, benchmark 1071 — maintenance
risk, not defects).

| Era | Status | Evidence |
|---|---|---|
| v1 core pipeline | built | core.py + test_core/test_metrics; live QQQ run works |
| v2 issuer holdings / depth / overlap / history | built | providers/issuer_holdings, test_overlap, test_history |
| v3 signals + screener (FMP) | built | core signal subscores, test_signals*, test_screener |
| v4 HTML research report | built | report/builder.py, test_report_builder (but see F-10) |
| Benchmark resolver overhaul | **built-but-was-uncommitted** | benchmark.py; **the entire Phase-A story (F-0)** |
| v5 | n/a | no v5 era in git log or README — numbering skips to v6 |
| v6 portfolio Markowitz/CAPM | built | mpt.py + portfolio*.py; M2 mutation confirms live tests |
| v7 holding detail + attribution | built | holding_detail.py, attribution.py; B2 live consistency |
| v8 CIO visual analytics | built | visual_analytics.py, active_weights.py; M3 mutation kills |
| v9 per-stock report | built | stock_*.py + report/stock_builder; 112 tests |
| pywebview web UI migration | built | fund_webview.py + ui/web + api.py |
| PDF export (weasyprint/browser fallback) | built | report/pdf.py, test_pdf |
| Windows packaging | built-not-verified-here | build.bat + .spec (§4) |
| FastAPI public web app | **not built** (superseded) | F-15 |
| Education / glossary layer | partial | glossary.py exists but is stock-report-only, not app-wide (roadmap item) |
| Snapshot history | built (fund + portfolio + stock) | history.py schema v4; test_history, test_stock_checklist |

---

## 3. Verdict

**Is this program trustworthy for real users today? Now — cautiously yes for the
analysis itself; before this audit — no, because of the benchmark.**

The math is correct (verified independently, not just by its own tests, which
the mutation check proves are real), the cross-surface numbers are consistent
live, the data discipline is genuinely hardened, and the compliance stance holds
in substance. The benchmark subsystem — which colours every relative number in
the app — was the one load-bearing failure, and it failed not because the logic
was wrong but because **the fix was never committed and, once running, was
silently defeated by a dead metadata fallback (F-2) and stale cap bounds
(F-3)**. All of that is now fixed, evidenced, and pinned by a permanent battery.

**The single item that most threatens trust is not a formula — it is release
discipline.** The best fix in the world, sitting untracked in a working tree
(F-0), is invisible to every user; a dead agent silently inverting a beta in
the main tree (B6) is the same failure mode one keystroke away. The math is
sound; the pipeline that ships it is not yet. Before any new feature: get every
working-tree change committed, add a CI job that runs the battery on a clean
checkout, and never let "it passes on my machine" stand in for "it shipped."

---

## 4. Could NOT verify in this environment — run these to close the gaps

| # | Item | Why unverifiable here | Command for the user |
|---|---|---|---|
| U1 | Frozen-build data resolution (`sys._MEIPASS`) | no Windows / no PyInstaller run | On Windows: `build.bat`, then `dist\FundAnalyzer\FundAnalyzer.exe --selfcheck`, then `benchmark-debug ARTSX` from the exe and confirm IWO |
| U2 | WebView2 render + honest fallback | macOS uses WKWebView, not WebView2 | On a clean Windows box without WebView2 runtime: launch the exe, confirm the fallback message; then install runtime and confirm render |
| U3 | Full live battery re-run (all 12 funds, both report + debug) | Yahoo rate-limits mid-batch; several funds need retries | `for T in ARTSX WCMIX FCNTX DODGX RPMGX DFSVX ODMAX FSPTX VBTLX SPY VTSAX FISMX; do python -m fund_analyzer benchmark-debug $T; sleep 20; done` |
| U3b | Live category values (F-2 fix) after cache expiry | fund-meta cached 24h; some entries predate the fix | Clear `~/.cache/fund_analyzer/fundmeta:*` then `benchmark-debug FCNTX` and confirm `raw category` is non-empty |
| U4 | FMP-enabled paths (signals, key sanitizer on 401/403) | no FMP key configured in this session | With a key in config: `python -m fund_analyzer QQQ` + open Signals; force a 401 (bad key) and grep the log for the key value (must be `***`) |
| U5 | Performance / provider call counts cold vs warm (B9) | network too rate-limited to time cleanly | `python -c "import time,fund_analyzer.engine as e; ...; print(market.call_count)"` cold then warm; flag if warm ≠ ~0 |
| U6 | Full report + stock report + portfolio report banned-phrase sweep on LIVE data (B5) | ran offline fixtures only for the fund report | generate all three live and grep the rendered HTML for the F-11 missing words |

