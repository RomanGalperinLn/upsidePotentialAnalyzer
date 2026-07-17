# SPYGLASS — Decisions Log

Running log of judgment calls, newest last. Each entry: context → decision → why.

## 2026-07-17 — §18 reality probe (yfinance 1.2.0)

Probed live: SPY, VTSAX, VXUS, ARKK (funds); AAPL, BRK-B, 2330.TW (targets/quotes).
Fixtures saved under `tests/fixtures/` (scrubbed, timestamped, version-stamped).

**Observed shapes (pin: yfinance==1.2.0):**

1. `Ticker.funds_data.top_holdings` → `pd.DataFrame`, index name `Symbol`,
   columns `['Name', 'Holding Percent']`. Percent is ALREADY a fraction
   (SPY NVDA = 0.074997). Works for ETFs **and** for VTSAX (mutual fund) —
   the spec's worry about mutual funds returning nothing did not materialize
   for VTSAX, but the empty-holdings path stays implemented (§6.4).
2. `funds_data.asset_classes` → dict of position fractions
   (`stockPosition`, `cashPosition`, ...). Useful for a fund-level warning when
   `stockPosition` is low; NOT per-holding, so per-holding classification stays
   heuristic (§6.5).
3. **No holdings as-of date is exposed** by funds_data in 1.2.0 (checked
   attributes and payloads). → `holdings_as_of = None`; report prints
   "as-of date: unknown (Yahoo does not expose it)". Spec §6.6 satisfied on the
   honest branch.
4. `Ticker.analyst_price_targets` → flat dict
   `{'current', 'high', 'low', 'mean', 'median'}`. **No analyst count, no
   currency, no as-of** in this structure. → n_analysts comes from
   `info['numberOfAnalystOpinions']`; target `currency=None` (see #6);
   `as_of` = fetch time (documented as such — it is a retrieval timestamp, not a
   publication date; yfinance does not expose publication dates).
5. `fast_info['lastPrice']` and `fast_info['currency']` work (mapping-style
   access). `info['currentPrice']` present for equities as fallback.
6. **Target currency**: yfinance reports targets in the listing's own currency
   (verified: 2330.TW price 2335 TWD, mean target 2882.79 TWD — same unit).
   yfinance provides no explicit currency field on targets → we set
   `PriceTarget.currency=None` meaning "provider did not state it; presumed
   listing currency". §9.3 conflict detection therefore only triggers for
   providers that DO state a currency (FMP/Finnhub, phase 2). Never convert.
7. Foreign-listing coverage exists in some cases (2330.TW has 34 analysts) —
   good; `no_coverage` for foreign lines is possible but not universal.
8. VXUS top-10 includes `005930.KS`, `000660.KS`, `2330.TW`, `ASML.AS` —
   confirms resolution rule: dot-suffix of length >= 2 is an exchange suffix
   (pass through untouched); single-letter dot-suffix is a US share class
   (dot → dash).

**Version note:** yfinance 1.2.0 is a major release ahead of the 0.2.x line the
spec's field names were drawn from; the shapes above are what 1.2.0 actually
returns and are what the code + fixtures are built against. Pinned exactly in
pyproject.

## 2026-07-17 — model adaptations from probe (minimal, per §17)

- `PriceTarget.as_of` documents FETCH time for the yfinance provider (no
  publication timestamp exists upstream). The §9.2 "target as_of implausible"
  sanity gate therefore only applies to providers that supply real timestamps.
- `Holding.raw_symbol` is the DataFrame index value; Yahoo already uses its own
  symbology for US listings (dashes), so most quirks apply to OTHER fund
  sources — the resolver still normalizes defensively and is fully unit-tested.
- `n_analysts` lives only in `info`; when `analyst_price_targets` succeeds but
  `info` fetch fails, we keep the target with `n_analysts=None` (honest: count
  unknown, `low_confidence` flag NOT applied since unknown ≠ low).

## 2026-07-17 — bogus-ticker detection

Yahoo returns HTTP 404 internally but yfinance still yields a one-key dict
(`{'trailingPegRatio': None}`) for nonexistent symbols — so "info is non-empty"
proves nothing. Existence check = `quoteType` present OR a long/short name
present. `FAKETICK` now raises `FundLookupError` → exit 3 (all-failed) as the
Phase-1 gate requires. Found by the live acceptance run, not by fixtures —
which is exactly why the gate demands live runs.

## 2026-07-17 — share-class vs exchange-suffix ambiguity (live bug, VXUS)

`AZN.L` (AstraZeneca, LSE) was being converted to `AZN-L` by the generic
"single-letter dot suffix = US share class" rule — the same shape as `BRK.B`.
Fix: only recognized CLASS letters {A,B,C,K} convert; single-letter EXCHANGE
suffixes (L, T, V, F, ...) pass through. The sets don't overlap today; any new
class letter is a one-line QUIRKS addition. Found by the phase-2 live cold run
on VXUS — third live-run catch of this build.

## 2026-07-17 — misc phase-2 decisions

- Cache key is `holdings:{fund}:{top_n}` (spec said `holdings:{fund}`): a cached
  top-10 answer is not a valid answer to `--top 15`. Correctness over literalism.
- Negative target/quote results are cached with the same TTLs — "we asked and
  Yahoo had nothing" is real information; avoids re-hammering uncovered symbols.
- `pytest-cov` used TRANSIENTLY to verify the §14 coverage bar (compute 97%,
  resolve 94%, cache 89%); not added to project dependencies (§16 closed list).
- `service.py` added as the cache-aware pipeline core (architecture addition;
  cli.py stays thin, doctor/compare reuse it).
- FMP/Finnhub: price-target endpoints are typically paid-tier; adapters detect
  401/402/403 at runtime, disable themselves for the run, and `doctor` reports
  the plan situation. Documented in README. Never assumed free.

## 2026-07-17 — resolution is code, not data (cache design fix)

The holdings cache stored RESOLVED symbols, so the AZN.L resolver fix was
invisible until the 24h TTL expired. Fix: the cache stores what the fund
reported; `normalize()`/`classify_asset()` re-run on every cache read. Resolver
improvements now apply instantly to cached data.
