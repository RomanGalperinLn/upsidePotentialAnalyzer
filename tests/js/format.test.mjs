// Pure frontend-logic tests — the formatters and table helpers in
// ui/web/js/format.js. Run with Node's built-in test runner (no npm deps):
//     node --test tests/js/
// These mirror the Python report formatters; a mismatch here means the live
// UI and the exported report would disagree.

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  pct, money, num, ordinal, signClass, flagGlyphs, sortRows, passesCriterion, errorHint,
} from "../../ui/web/js/format.js";

test("pct: places, sign, and null/NaN → n/a", () => {
  assert.equal(pct(0.1234), "12.3%");
  assert.equal(pct(0.1234, 2), "12.34%");
  assert.equal(pct(0.1, 1, true), "+10.0%");
  assert.equal(pct(-0.1, 1, true), "-10.0%");
  assert.equal(pct(null), "n/a");
  assert.equal(pct(NaN), "n/a");
});

test("money: thousands + em-dash for missing", () => {
  assert.equal(money(1234.5), "1,234.50");
  assert.equal(money(null), "—");
  assert.equal(money(NaN), "—");
});

test("num: fixed places, n/a for missing", () => {
  assert.equal(num(3.14159, 2), "3.14");
  assert.equal(num(null), "n/a");
});

test("ordinal: english suffixes incl. the teens", () => {
  assert.equal(ordinal(1), "1st");
  assert.equal(ordinal(2), "2nd");
  assert.equal(ordinal(3), "3rd");
  assert.equal(ordinal(4), "4th");
  assert.equal(ordinal(11), "11th");
  assert.equal(ordinal(12), "12th");
  assert.equal(ordinal(13), "13th");
  assert.equal(ordinal(21), "21st");
  assert.equal(ordinal(93), "93rd");
  assert.equal(ordinal(null), "n/a");
});

test("signClass: pos/neg/na", () => {
  assert.equal(signClass(0.1), "pos");
  assert.equal(signClass(0), "pos");
  assert.equal(signClass(-0.1), "neg");
  assert.equal(signClass(null), "na");
});

test("flagGlyphs: known flags map to glyphs, unknown ignored", () => {
  assert.equal(flagGlyphs(["few-analysts"]), "†");
  assert.equal(flagGlyphs(["few-analysts", "wide-dispersion"]), "†~");
  assert.equal(flagGlyphs([]), "");
  assert.equal(flagGlyphs(null), "");
  assert.equal(flagGlyphs(["nonsense"]), "");
});

test("sortRows: descending by number, missing values last, non-mutating", () => {
  const rows = [{ x: 1 }, { x: 3 }, { x: null }, { x: 2 }];
  const out = sortRows(rows, "x");
  assert.deepEqual(out.map(r => r.x), [3, 2, 1, null]);
  // original untouched
  assert.deepEqual(rows.map(r => r.x), [1, 3, null, 2]);
});

test("sortRows: ascending and string fields", () => {
  assert.deepEqual(sortRows([{ x: 2 }, { x: 1 }], "x", false).map(r => r.x), [1, 2]);
  assert.deepEqual(sortRows([{ s: "b" }, { s: "a" }], "s", false).map(r => r.s), ["a", "b"]);
});

test("passesCriterion: operators and NA handling", () => {
  assert.equal(passesCriterion({ u: 0.2 }, "u", ">", 0.1), true);
  assert.equal(passesCriterion({ u: 0.05 }, "u", ">", 0.1), false);
  assert.equal(passesCriterion({ u: 0.1 }, "u", ">=", 0.1), true);
  assert.equal(passesCriterion({ u: 0.1 }, "u", "<", 0.2), true);
  assert.equal(passesCriterion({ s: "Technology" }, "s", "contains", "tech"), true);
  assert.equal(passesCriterion({ u: null }, "u", ">", 0.1), false);
  assert.equal(passesCriterion({ u: null }, "u", ">", 0.1, true), true);
});

test("errorHint: yahoo_blocked gets a wait hint, others pass message through", () => {
  assert.match(errorHint("yahoo_blocked", "Yahoo blocked the request"), /rate-limiting/);
  assert.equal(errorHint("not_a_fund", "'AAPL' is a stock, not a fund."), "'AAPL' is a stock, not a fund.");
  assert.equal(errorHint("input", "bad input"), "bad input");
});
