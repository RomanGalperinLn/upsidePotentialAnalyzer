# Stock report — quality defect list (Phase A)

Diagnosed against rendered output, not by reading code. Battery of five profiles
covering every data condition, each rendered to HTML **and** PDF (WeasyPrint):

| Profile | Ticker | Condition |
|---|---|---|
| `MEGA`  | AAPL-class | mega-cap, full FMP data, 5y history, dividends, ownership |
| `MID`   | ETSY-class | mid-cap, partial fundamentals, no dividends/insider |
| `THIN`  | CRAI-class | thin small-cap: 2 analysts, 1 peer, ~no fundamentals, 1y history |
| `ADR`   | ASML-class | foreign ADR: non-USD currency, foreign domicile, full peers |
| `NOFMP` | AAPL-class | degraded mode — no FMP client at all |

No network or FMP key was available in this environment, so the battery runs on
the richest fixtures (as permitted by A1). Fixture seeds are distinct per symbol
and the price series is scaled to end at the quoted price, so no defect below is
a fixture artifact.

Severities: **R** = report-ruining · **U** = ugly · **P** = polish.

## Status summary

All 23 defects are **fixed**; none deferred. Each fix carries a regression test
in `tests/test_report_quality.py` or `tests/test_news.py`.

| # | Severity | Defect | Status | Guarded by |
|---|---|---|---|---|
| D1 | R | Key-figures n/a wall | fixed | `test_thin_report_collapses_the_key_figures_grid` |
| D2 | R | Peer table dash grid | fixed | `test_thin_report_collapses_the_peer_grid` |
| D3 | R | Unscored rows print raw inputs | fixed | `test_degraded_report_has_no_empty_framed_block` |
| D4 | R | Checklist `> n/a` comparator | fixed | `test_unmeasurable_checklist_row_has_no_broken_comparator` |
| D5 | R | No page-1 hierarchy | fixed | `test_price_day_move_target_and_changes_are_on_page_one` |
| D6 | R | Day move not computed | fixed | `test_day_move_is_derived_and_dated` |
| D7 | R | No confidence line | fixed | `test_confidence_line_states_facts_and_flags_thin_coverage` |
| D8 | R | Degraded identity repeats the ticker | fixed | `test_degraded_identity_does_not_repeat_the_ticker` |
| D9 | R | No page numbers / running header | fixed | `test_every_page_is_numbered_and_carries_the_running_header` |
| D10 | R | `_money` duplicated and divergent | fixed | `test_money_no_longer_disagrees_across_modules` |
| D11 | U | Money precision flips at $100 | fixed | `test_prices_align_on_the_decimal_point` |
| D12 | U | Orphan headings at page bottoms | fixed | `test_no_heading_is_stranded_at_the_foot_of_a_page` |
| D13 | U | Half-empty pages from hard breaks | fixed | `test_no_half_empty_page` |
| D14 | U | snake_case keys in prose | fixed | `test_no_snake_case_metric_keys_reach_the_page` |
| D15 | U | "Inputs (raw)" / bare sub-scores | fixed | `test_sub_scores_are_labelled_as_sub_scores` |
| D16 | U | Empty relationship card | fixed | `test_degraded_report_has_no_empty_framed_block` |
| D17 | U | 6.5pt chart source, no subtitle | fixed | `test_every_figure_carries_a_title_and_a_sourced_subtitle`, `test_no_font_is_below_the_legible_floor` |
| D18 | U | Disclaimer above the fold | fixed | `test_disclaimer_no_longer_precedes_the_facts` |
| D19 | U | Glossary dominates / defines unused terms | fixed | `test_glossary_only_defines_terms_the_report_uses` |
| D20 | P | "among 1 sector peers" | fixed | `test_no_plural_disagreement_on_a_count_of_one` |
| D21 | P | Mixed minus glyphs | fixed | `test_one_minus_glyph_in_rendered_numbers` |
| D22 | P | No zebra; `nowrap` everywhere | fixed | `.zebra` / `.peers` rules in `_STOCK_CSS` |
| D23 | P | `n/a (n=0)` median cells | fixed | `test_peer_median_over_zero_observations_is_not_a_cell` |

Two further defects were found *during* the fixes and are also fixed:

* **`format.money` rendered negatives as `$-5.70M`** — the sign was being placed
  between the currency symbol and the digits. Now `−$5.70M`
  (`test_conventions`).
* **The new `@page` running header interpolated a provider-supplied company name
  into a CSS `content:` string**, where HTML escaping does nothing. Caught by the
  existing hardening test `test_stock_report_escapes_company_description`; fixed
  with a character allowlist (`_css_string`), not an escape routine.

Battery measurements after the fixes (same five profiles):

| | MEGA | MID | THIN | ADR | NOFMP |
|---|---|---|---|---|---|
| PDF pages (before → after) | 7 → 8 | 8 → 7 | 5 → 6 | — → 8 | 6 → 7 |
| Headings stranded at a page foot | 3 → **0** | 3 → **0** | 2 → **0** | 4 → **0** | 4 → **0** |
| Half-empty pages (text-light, no figure) | — → **0** | — → **0** | — → **0** | — → **0** | — → **0** |
| Lowest table data ratio | 0.83 → **1.00** | 0.69 → **0.94** | 0.50 → **0.74** | 0.83 → **0.90** | 0.67 → **0.74** |
| Key-figures grid data ratio | 1.00 | 0.57 | 0.17 → *collapsed* | 0.91 | 0.13 → *collapsed* |

Page counts rose slightly because the Recent-headlines section was added and
because charts and headings now move as units rather than being split; no page
is half empty and no heading is stranded, which is what §2.6 asks for.

---

## Report-ruining

### D1 · §2.1 · Key-figures grid is an n/a wall — `THIN`, `NOFMP` · Fundamentals & Key Figures
Measured data ratio: **THIN 0.17** (4 of 23), **NOFMP 0.13** (3 of 23). Rendered:

```
Market cap $1.18B  Enterprise value n/a  P/E (TTM) n/a  P/E (fwd) n/a  PEG n/a
P/B n/a  P/S n/a  EV/EBITDA n/a  Gross margin n/a  Operating margin n/a
Net margin 5.8%  Return on equity n/a  Return on assets n/a  Debt / equity n/a
Current ratio n/a  FCF yield n/a  Revenue growth n/a  EPS growth n/a
Dividend yield n/a  Payout ratio n/a  Beta n/a  Average volume 61.0K
Shares outstanding 6.80M
```

Nineteen dashes to deliver three facts. Must collapse to one informative line.

### D2 · §2.1 · Peer table degenerates to a dash grid — `THIN` · Comparison & Sector
Data ratio 0.50, and every median cell is `n/a (n=0)`:

```
Symbol       P/E (fwd)  P/B        EV/EBITDA  ROE        Net margin  Rev. growth  Div. yield
CRAI (this)  n/a        n/a        n/a        n/a        5.8%        n/a          n/a
ICFI         n/a        n/a        n/a        n/a        4.9%        n/a          n/a
Peer median  n/a (n=0)  n/a (n=0)  n/a (n=0)  n/a (n=0)  4.9% (n=1)  n/a (n=0)    n/a (n=0)
```

A 7-column table publishing one comparable metric against one peer.

### D3 · §2.1 · Unscored evaluation rows still print their raw inputs — all profiles
`NOFMP`, Global Evaluation:

```
Valuation vs peers      n/a   fwd P/E 29.8× vs n/a med; P/E 34.2× vs n/a med
Quality / fundamentals  n/a   n/a
Risk                    n/a   β -0.15 (R² 0.01) vs XLK, σ 36.5%
Momentum / technical    n/a   price vs 200d n/a
Ownership               n/a   insider n/a, institutional n/a
```

`vs n/a med` and `insider n/a, institutional n/a` are n/a cells dressed as prose.
`Quality / fundamentals n/a n/a` is a literal double dash.

### D4 · §2.1 · Checklist renders a comparator against a missing threshold — `THIN`, `NOFMP`
```
Price above its 200-day average    $214    > n/a    n/a    Price history
```
`> n/a` is not a threshold. The row should read as unmeasurable, not as a broken
comparison.

### D5 · §2.2 · No page-1 hierarchy — price and analyst view are not on page 1
`MEGA` page 1, in order: company name → generated identity sentence → quoted
blurb → `NASDAQ · Consumer Electronics · $3.28T` → nominative note → the full
100-word disclaimer → Global Evaluation. **The share price ($214.29) never
appears on page 1** except buried inside a table's raw-inputs cell:

```
Analyst consensus   +0.45   upside 14.6%, target $246, 41 analysts
```

Ten seconds on page 1 answers neither "what does it cost" nor "what do analysts
think" at a glance.

### D6 · §2.2 · Day move is not computed anywhere in the report
`UpsideQuote` has no previous close and nothing derives one from the price
series, so the "price and day move" requirement has no data behind it.

### D7 · §2.7 · The stock report has no confidence line at all
`data_quality.assess` is fund-shaped and is never called on the stock path.

### D8 · §2.2 · Degraded identity header renders the ticker three times — `NOFMP`
```
AAPL AAPL AAPL (AAPL) operates in the Technology sector. $3.28T
```
`name` falls back to the symbol, so the H1 is "AAPL AAPL" and the identity
sentence restates it. Degraded mode looks broken, not designed.

### D9 · §2.6 · No page numbers, no running header — every profile
The only `@page` rule in the shared stylesheet is `@page { margin: 14mm; }`.
`report/pdf.py`'s module docstring claims the print CSS provides "page breaks,
repeating table headers, page numbers" — the page-number part is not implemented.

### D10 · §2.4 · `_money` is duplicated in four modules and they disagree
Identical-looking helpers live in `stock_builder.py:408`, `stock_sections.py:37`,
`stock_eval.py:60`, `stock_checklist.py:38`. The checklist copy lacks the
trillions branch:

```
$3.28e12 →  stock_sections $3.28T · stock_builder $3.28T · stock_eval $3.28T
            stock_checklist $3280.00B
```

Same number, same report, two renderings.

---

## Ugly

### D11 · §2.4 · Money precision flips mid-row at $100 — every profile
52-week block, one line, three magnitudes:
```
52-week position   $96.09   $151   Current $103 · 13% of range
```

### D12 · §2.6 · Orphan headings at page bottoms — `MEGA`, `THIN`, `NOFMP`
Every profile ends page 1 on the Checklist heading and its intro note, with the
table itself starting on page 2. `MEGA` p1 tail / p2 head:
```
p1 …thresholds — not a scoring system, rating, or recommendation.
p2  Criterion Value Threshold Status Source  Positive trailing earnings…
```

### D13 · §2.6 · Half-empty pages from hard page-break divs
Extracted text per page, `MEGA`: p1 2374 ch, p2 855, **p3 484**, p4 1261, p5 2633.
`THIN` p3 712 ch; `NOFMP` p2 748, p3 619. The unconditional
`<div class='page-break'>` between sections fires regardless of remaining space.

### D14 · §2.8 · Raw snake_case metric keys leak into rendered prose — all profiles
```
Quality / fundamentals   -0.13   net_margin 24.7%, roe 147.0%, revenue_growth 6.1%
```

### D15 · §2.8 · Debug-ish column header and bare sub-scores
Column header `Inputs (raw)`; cell `insider -0.54, institutional +0.78` shows
internal sub-score values with no unit or explanation.

### D16 · §2.1 · Relationship card renders an empty frame instead of collapsing — `NOFMP`
```
Sector ETF
n/a
```
A titled card whose entire body is a dash.

### D17 · §2.3 · Chart source text is illegible at print size
`charts._finish` stamps the source line at `fontsize=6.5` in figure coordinates.
The 9in-wide figure is scaled to ~7.1in of printable width, giving ~5.1pt
effective. There is also no subtitle band — window/source/as-of are either in the
title string or in that footer, inconsistently per chart.

### D18 · §2.2 · The 100-word disclaimer sits above the fold on page 1
It precedes all content, pushing the analytical material below it.

### D19 · §2.1/§2.6 · Glossary dominates the document
`MEGA` is 7 pages; pages 5–7 are glossary. `THIN` spends 2 of 5 pages on it, and
defines Debt/equity, Return on equity and Revenue growth — all of which that
report renders as `n/a`.

---

## Polish

### D20 · §2.8 · Plural grammar with a count of one — `THIN`, `NOFMP`
```
Composite standing: 50th percentile among 1 sector peers within coverage
```

### D21 · §2.4 · Mixed minus glyphs in one document
`Beta of -0.15` (ASCII hyphen) alongside `on a −1 to +1 scale` (U+2212).

### D22 · §2.5 · No zebra striping; `white-space: nowrap` on every cell
The shared table rule sets `white-space: nowrap` for all `th, td`, so the
8-column peer table cannot wrap and overflows narrow print widths. Row banding
is absent; only hover striping exists, which does not survive to paper.

### D23 · §2.1 · `n/a (n=0)` median cells
A median cell that discloses it was computed from zero observations should not
be a cell at all.
