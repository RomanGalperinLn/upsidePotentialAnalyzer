# SPYGLASS

Command-line research tool: give it fund tickers (ETFs or mutual funds), it fetches each
fund's **top 10 holdings** from Yahoo Finance, pulls the **analyst consensus price target**
for each holding, and reports **upside potential** per holding plus a **weighted fund-level
upside** — with blunt disclosure of how much of the fund the numbers actually cover.

**Read-only. Never trades. Not investment advice.** "Upside" is the distance to analyst
~12-month consensus targets — it is *not* expected return, and analyst targets are
historically optimistic. Every human-readable output carries a mandatory caveats footer.

## Quickstart (< 5 minutes)

```bash
git clone <this repo> && cd upsidePotentialAnalyzer
python3 -m venv .venv && source .venv/bin/activate
pip install -e . --no-build-isolation
spyglass doctor              # verify environment + live endpoints
spyglass VOO                 # first report
```

## Usage

```bash
spyglass VOO QQQ VTSAX --export csv --out results/
spyglass --file funds.txt                     # one ticker per line, # comments ok
spyglass VOO --top 15 --min-analysts 5 --refresh
spyglass VOO --format json > voo.json         # pure JSON on stdout, logs on stderr
spyglass compare VOO QQQ --alloc 60,40        # merged portfolio + overlap table
spyglass doctor
```

Flags: `--top` (default 10, cap 25) · `--format table|json|csv|html` · `--export FMT`
(write file while still printing) · `--out DIR` · `--refresh` (bypass cache reads) ·
`--no-cache` · `--min-analysts N` · `--provider yfinance|fmp|finnhub` · `--verbose/--quiet`.

Exit codes: `0` all funds reported (warnings allowed) · `1` some failed · `2` usage error ·
`3` all failed.

## Reading the report

- Per-holding rows: price, mean target, **upside %** (green/red), analyst count, source.
  `†` = fewer than 3 analysts (low confidence). `⚠` = suspect/conflicting data, excluded
  from aggregates but shown. Grey rows: no coverage / non-equity (cash, bonds…).
- **Coverage lines are inseparable from the upside lines**: the weighted upside is
  renormalized over *covered weight only*, so you always see how much of the fund it
  actually represents — and how little of the whole fund the top-10 is.
- Statuses: `ok`, `no_coverage`, `not_equity`, `resolution_failed`, `suspect`,
  `data_conflict`, `fetch_error`. Nothing is silently dropped.

## Data sources & honesty

- Default (keyless): **yfinance 1.2.0** (pinned; unofficial Yahoo endpoints — values can
  be wrong, stale, or missing; holdings as-of dates are not exposed and are reported as
  unknown).
- Optional, key-gated: **FMP** (`SPYGLASS_FMP_KEY`) and **Finnhub**
  (`SPYGLASS_FINNHUB_KEY`). Both typically require **paid plans** for price targets; the
  adapters detect 401/402/403 at runtime, disable themselves for the run, and
  `spyglass doctor` reports your plan situation. No scraping, ever; no fabricated targets,
  ever — a holding either has a real consensus from a named provider or is reported
  uncovered.
- Caching (politeness): holdings 24h · targets 12h · quotes 15min, under your platform
  cache dir. Jittered delays between Yahoo calls; backoff on 429/5xx; batch runs warn
  before ~150+ network calls. A warm re-run takes well under a second.
- `aliases.toml` (optional, cwd): `"2330.TW" = "TSM"` substitutes listings **only** when
  you explicitly opt in; such rows are flagged `aliased`.

## JSON schema (`--format json` / `--export json`)

```jsonc
{
  "schema_version": 1,
  "disclaimer": "...",
  "funds": [{
    "fund_symbol": "VOO", "fund_name": "...", "fund_type": "ETF",
    "holdings_as_of": null,            // Yahoo does not expose it
    "top_n": 10,
    "rows": [{
      "holding": {"raw_symbol": "NVDA", "symbol": "NVDA", "name": "NVIDIA Corp",
                   "weight": 0.075, "asset_class": "equity"},
      "quote":   {"symbol": "NVDA", "price": 207.5, "currency": "USD",
                   "as_of": "2026-07-17T08:00:00+00:00"},   // null if unavailable
      "target":  {"symbol": "NVDA", "mean": 301.97, "median": 300.0, "high": 400.0,
                   "low": 200.0, "n_analysts": 58, "currency": null,
                   "provider": "yfinance", "as_of": "..."}, // null if uncovered
      "upside_pct": 0.4553,            // full precision; null unless status == "ok"
      "status": "ok",
      "flags": []                       // e.g. ["low_confidence", "aliased"]
    }],
    "weighted_upside_covered": 0.28,   // renormalized over covered weight ONLY
    "mean_upside_covered": 0.296,
    "covered_count": 10, "total_count": 10,
    "covered_weight": 0.363, "top10_weight": 0.363,
    "warnings": ["..."],
    "generated_at": "..."
  }]
}
```

CSV: one row per holding — fund, rank, symbols, name, asset class, weight, price/currency/
timestamp, target fields, provider, upside, status, flags. HTML: single self-contained
file (inline CSS, no CDN), same content incl. the caveats block.

## Development

```bash
pip install -e ".[dev]" --no-build-isolation
pytest                    # 88 tests, zero network (recorded fixtures)
pytest -m live            # one live end-to-end test, run manually
```

`DECISIONS.md` logs every judgment call, including three bugs found only by live runs
(bogus-ticker detection, the AZN.L share-class/exchange-suffix ambiguity, resolver output
being wrongly cached).
