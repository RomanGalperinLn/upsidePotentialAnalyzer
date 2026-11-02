# Fund Analyzer — guide for Claude

Python fund/stock research tool: CLI (`python -m fund_analyzer`), a pywebview desktop
UI (`fund_webview.py` hosting `ui/web/`), and a legacy CustomTkinter GUI (`fund_gui.py`).
Data from Yahoo (yfinance), FMP, TwelveData. README.md is the long-form spec.

## Commands

```bash
.venv/bin/python -m pytest -q --ignore=tests/test_gui_smoke.py   # full offline suite (what CI runs)
.venv/bin/python -m pytest -m security -q                         # security regression suite
.venv/bin/python -m pytest tests/test_benchmark_battery.py tests/test_degenerate_benchmark.py -q
node --test "tests/js/*.test.mjs"                                 # frontend logic tests
.venv/bin/python -m fund_analyzer QQQ                             # live run (needs network)
.venv/bin/python -m fund_analyzer benchmark-debug ARTSX           # explain benchmark choice
.venv/bin/python fund_webview.py --serve                          # UI in a normal browser
.venv/bin/python -m uvicorn fund_analyzer.web.app:app --port 8000  # the website, locally
```
Subcommands: overlap, screen, report, stock-report, turnover, benchmark-debug,
portfolio, attribution, holding, active.

## Layout

- `fund_analyzer/providers/` — the ONLY place that talks to the network. `yahoo.py` is the
  only file importing yfinance. New data source = new provider satisfying `providers/base.py`.
- `core.py` / `analytics.py` / `mpt.py` / `benchmark.py` — pure math, no I/O.
- `engine.py` — `analyze_fund()` facade the UIs call. `api.py` — the pywebview JS bridge.
- `report/` — HTML report builder, charts, PDF (WeasyPrint), narrative text.
- `ui/web/` — desktop frontend; talks to Python via `window.pywebview.api` (not HTTP).
- `web/` — the website (FastAPI): ticker → report via the CLI in a subprocess, shared cache,
  per-IP/daily/queue limits (`service.py`). One process only — state is in memory.
  Packaged by `Dockerfile`, hosted via `render.yaml`. Site text must pass the banned-phrase filter.
- `tests/` — fully offline: fake providers, fixtures in `tests/data/`.

## Rules (non-negotiable)

1. **Tests never touch the network.** Use the fake providers / fixtures. A test that
   needs live data is a bug. CI also fails if the suite modifies the working tree.
2. **No secrets in the repo, ever.** Keys come from `FMP_API_KEY` / `TWELVEDATA_API_KEY`
   env vars or the per-user config (`~/.fundanalyzer/`), never source. Don't print keys,
   don't put realistic-looking fake keys in code/tests/docs — gitleaks runs on full history.
3. **Descriptive, never advisory.** No buy/sell/recommendation/return-prediction language
   in any generated text or UI chrome. All generated prose goes through the banned-phrase
   filter in `report/narrative.py` (`BANNED_PHRASES`) — extend it, don't bypass it.
4. **Security controls stay on:** ticker allowlist (`security.sanitize_ticker`), CSV-injection
   guard, log redaction, export escaping. Changes there need a `-m security` test.
5. **Benchmarks:** any benchmark-resolution change must keep `test_benchmark_battery.py`
   and `test_degenerate_benchmark.py` green (QQQ/S&P trackers, ARTSX → small-growth).
6. Honest degradation over silent fallbacks: when data is missing, say so in the output.

## Workflow

- Plan first for anything touching more than one module; small verified steps.
- Run the relevant tests before saying something works; paste the output.
- Commit in logical units with clear messages. Never commit to `main` directly when
  working from an issue — branch and open a PR.
- macOS PDF rendering needs `brew install pango` + `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`;
  PDF tests self-skip without it.
