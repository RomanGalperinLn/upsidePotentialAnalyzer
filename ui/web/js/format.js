// Pure formatting + table-model helpers. No DOM, no bridge — unit-tested with
// Node (see tests/js/format.test.mjs). Mirrors the Python report formatters so
// the live UI and the exported report read consistently.

export function pct(v, places = 1, signed = false) {
  if (v == null || Number.isNaN(v)) return "n/a";
  const s = (v * 100).toFixed(places);
  return (signed && v >= 0 ? "+" : "") + s + "%";
}

export function money(v, places = 2) {
  if (v == null || Number.isNaN(v)) return "—";
  return v.toLocaleString("en-US", { minimumFractionDigits: places, maximumFractionDigits: places });
}

export function num(v, places = 2) {
  if (v == null || Number.isNaN(v)) return "n/a";
  return Number(v).toFixed(places);
}

export function ordinal(n) {
  if (n == null || Number.isNaN(n)) return "n/a";
  n = Math.round(n);
  const s = ["th", "st", "nd", "rd"];
  const v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}

// Class name for a signed numeric cell.
export function signClass(v) {
  if (v == null || Number.isNaN(v)) return "na";
  return v >= 0 ? "pos" : "neg";
}

// Holdings flag glyphs (mirrors report.text._row_flags).
export function flagGlyphs(flags) {
  if (!flags) return "";
  let s = "";
  if (flags.includes("few-analysts")) s += "†";
  if (flags.includes("suspect")) s += "!";
  if (flags.includes("wide-dispersion")) s += "~";
  if (flags.includes("targets-disagree")) s += "‡";
  return s;
}

// Sort an array of row objects by a numeric/string field; missing values last.
export function sortRows(rows, field, descending = true) {
  const copy = rows.slice();
  copy.sort((a, b) => {
    const av = a[field], bv = b[field];
    const am = av == null, bm = bv == null;
    if (am && bm) return 0;
    if (am) return 1; // missing always last
    if (bm) return -1;
    if (typeof av === "string" || typeof bv === "string")
      return descending ? String(bv).localeCompare(String(av)) : String(av).localeCompare(String(bv));
    return descending ? bv - av : av - bv;
  });
  return copy;
}

// Client-side mirror of a screener predicate: does row pass `crit`?
// (The authoritative filter is server-side; this powers live re-sort/refilter
// of an already-fetched result set without a round-trip.)
export function passesCriterion(row, field, op, value, includeNa = false) {
  const v = row[field];
  if (v == null) return includeNa;
  switch (op) {
    case ">": return v > value;
    case ">=": return v >= value;
    case "<": return v < value;
    case "<=": return v <= value;
    case "==": return v === value;
    case "contains": return String(v).toLowerCase().includes(String(value).toLowerCase());
    default: return false;
  }
}

// Short human error text keyed by the bridge's error `kind`.
export function errorHint(kind, message) {
  switch (kind) {
    case "yahoo_blocked": return message + " (Yahoo is rate-limiting — wait a minute.)";
    case "fmp_auth": return message;
    case "fmp_quota": return message;
    case "not_a_fund": return message;
    default: return message;
  }
}
