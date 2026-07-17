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
