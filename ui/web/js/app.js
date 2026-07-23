// App shell: theme, nav/tab routing, and the five tab views. Each view is a
// thin renderer over engine JSON; no analysis lives here. Long tasks go
// through startTask() (off-thread in Python, streamed back), with the client
// half of the run-id guard handled in api.js.

import { call, startTask, isNative } from "./api.js";
import * as fmt from "./format.js";
import * as charts from "./charts.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };

let CONFIG = { theme: "dark" };
let GLOSSARY = {};   // key -> {term, definition}; fetched once at boot (single source)
const state = {}; // per-tab last result, preserved across tab switches

// Definition text for a glossary key, or "" if undefined. Used for hover hints.
function hint(key) { const e = GLOSSARY[key]; return e ? `${e.term} — ${e.definition}` : ""; }
// Apply a hover definition to an element (native tooltip + dotted-underline cue).
function withHint(elm, key) {
  const h = hint(key);
  if (h) { elm.title = h; elm.classList.add("hint"); }
  return elm;
}
const DEFAULT_HOLDING_ROWS = 25;
const holdingCache = new Map();   // fund:symbol:window -> detail (§3.7 instant reopen)

// A holdings row supports a detail view only if it's an equity line (§1.2/1.3).
function isAnalyzable(r) {
  if (!r || !r.symbol) return false;
  if ((r.flags || []).includes("non-equity")) return false;
  const qt = (r.quote_type || "").toUpperCase();
  if (qt && qt !== "EQUITY") return false;
  return r.weight == null || r.weight > 0;
}

// ---- boot ------------------------------------------------------------------

async function boot() {
  const cfg = await call("get_config");
  if (cfg && cfg.ok) CONFIG = cfg.data;
  const gl = await call("glossary");
  if (gl && gl.ok) GLOSSARY = gl.data;
  const themeParam = new URLSearchParams(location.search).get("theme");
  applyTheme(themeParam || CONFIG.theme || "dark");
  wireNav();
  wireTheme();
  Views.analyze.init();
  Views.compare.init();
  Views.history.init();
  Views.signals.init();
  Views.screener.init();
  Views.portfolio.init();
  $("#mode-badge").textContent = isNative() ? "" : "browser-dev (mock data)";
  switchTab("analyze");
  // Demo mode (?demo=1): prefill + run one analysis on boot. Handy for docs,
  // screenshots, and the browser-dev workflow; harmless in normal use.
  const params = new URLSearchParams(location.search);
  const demo = params.get("demo");
  if (demo) {
    $("#an-ticker").value = demo === "1" ? "QQQ" : demo;
    Views.analyze.run();
    if (params.get("why")) setTimeout(() => Views.analyze.whyBenchmark(), 400);
    if (params.get("hd")) setTimeout(() => openHolding("QQQ", params.get("hd")), 700);
  }
  if (params.get("pf")) {                       // demo: drive the Portfolio tab (mock)
    switchTab("portfolio");
    startTask("start_portfolio", ["ticker,shares\nAAPL,20\n", {}], {
      onDone: d => { state.portfolio = d; Views.portfolio.render(d); },
    });
  }
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("#theme-label").textContent = theme === "dark" ? "Dark" : "Light";
}
function wireTheme() {
  $("#theme-toggle").addEventListener("click", async () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next); CONFIG.theme = next;
    await call("set_config", { theme: next });
    // charts read colours at build time — redraw the active tab's charts
    const active = $(".view.active")?.id?.replace("view-", "");
    Views[active]?.redraw?.();
  });
}
function wireNav() {
  $$(".nav button").forEach(b => b.addEventListener("click", () => switchTab(b.dataset.tab)));
}
function switchTab(tab) {
  $$(".nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".view").forEach(v => v.classList.toggle("active", v.id === `view-${tab}`));
  Views[tab]?.onShow?.();
}

// ---- shared render helpers -------------------------------------------------

function status(node, text, isErr = false) { node.textContent = text || ""; node.classList.toggle("err", !!isErr); }
function progress(node, i, n) { node.style.width = n ? `${Math.min(100, (i / n) * 100)}%` : "0%"; }
function onErr(node, msg) { status(node, fmt.errorHint(msg.kind, msg.error || "error"), true); }

function tableFromRows(headers, rows) {
  const scroll = el("div", "table-scroll");
  const t = el("table");
  const thead = el("thead");
  const htr = el("tr");
  headers.forEach(h => {
    const th = el("th", h.cls, h.label);
    if (h.sort) { th.dataset.sort = h.sort; th.classList.add("sortable"); }
    if (h.hint) withHint(th, h.hint);          // hover definition on the column header
    htr.appendChild(th);
  });
  thead.appendChild(htr); t.appendChild(thead);
  const tb = el("tbody");
  rows.forEach(r => tb.appendChild(r));
  t.appendChild(tb); scroll.appendChild(t); return scroll;
}
function td(text, cls) { const e = el("td", cls); e.textContent = text; return e; }
function tdSigned(v, places = 1) { const e = el("td", fmt.signClass(v)); e.textContent = fmt.pct(v, places, true); return e; }

// ============================================================================
//  VIEWS
// ============================================================================

const Views = {};

// ---- Analyze ---------------------------------------------------------------
Views.analyze = {
  init() {
    $("#an-run").addEventListener("click", () => this.run());
    $("#an-ticker").addEventListener("keydown", e => { if (e.key === "Enter") this.run(); });
    // Mode switch: re-render from already-fetched data when that mode is present
    // (analyst/valuation always are); only implied_move needs a fresh fetch.
    $("#an-mode").addEventListener("change", () => {
      const mode = $("#an-mode").value;
      if (state.analyze && state.analyze.modes && state.analyze.modes[mode]) this.render(state.analyze);
      else if (state.analyze) this.run();
    });
    $("#an-report").addEventListener("click", () => exportReport(state.analyze?.fund, "html", $("#an-status")));
    $("#an-pdf").addEventListener("click", () => exportReport(state.analyze?.fund, "pdf", $("#an-status")));
    $("#an-why").addEventListener("click", () => this.whyBenchmark());
    $("#attr-window").addEventListener("change", () => this.attribution());
    $("#an-turnover-run").addEventListener("click", () => runTurnover(state.analyze?.fund));
    // holdings-map controls (§1/§2)
    $$("#an-maps button[data-map]").forEach(b => b.addEventListener("click", () => {
      state.mapKind = b.dataset.map;
      $$("#an-maps button[data-map]").forEach(x => x.classList.toggle("active", x === b));
      $("#map-yaxis-field").style.visibility = state.mapKind === "bubble" ? "visible" : "hidden";
      this.renderMap();
    }));
    $("#map-yaxis").addEventListener("change", () => this.visualAnalytics());
    // delegated: click / Enter / Space on an equity row opens its detail (§3)
    const open = e => { const tr = e.target.closest("tr.clickable"); if (tr && tr.dataset.symbol) openHolding(state.analyze.fund, tr.dataset.symbol); };
    $("#an-table").addEventListener("click", open);
    $("#an-table").addEventListener("keydown", e => {
      if ((e.key === "Enter" || e.key === " ") && e.target.closest("tr.clickable")) { e.preventDefault(); open(e); }
    });
    initHoldingModal();
    // per-stock report (§11): direct ticker field + export
    $("#st-run").addEventListener("click", () => runStockReport($("#st-ticker").value.trim()));
    $("#st-ticker").addEventListener("keydown", e => { if (e.key === "Enter") runStockReport($("#st-ticker").value.trim()); });
    $("#st-export").addEventListener("click", () => exportStock(state.stockSymbol, "both", $("#st-status")));
  },
  whyBenchmark() {
    const ticker = (state.analyze?.fund || $("#an-ticker").value).trim();
    if (!ticker) return;
    const host = $("#an-benchmark"); host.classList.remove("hidden");
    host.innerHTML = `<div class="status">Resolving benchmark for ${ticker.toUpperCase()}…</div>`;
    $("#an-why").disabled = true;
    startTask("start_benchmark_debug", [ticker, {}], {
      onProgress: m => { host.innerHTML = `<div class="status">Benchmark: ${m.label}…</div>`; },
      onDone: d => { $("#an-why").disabled = false; renderBenchmarkTrace(host, d); },
      onError: m => { $("#an-why").disabled = false; host.innerHTML = `<div class="status err">${fmt.errorHint(m.kind, m.error || "error")}</div>`; },
    });
  },
  run() {
    const ticker = $("#an-ticker").value.trim();
    if (!ticker) return;
    const st = $("#an-status"); status(st, `Analyzing ${ticker.toUpperCase()}…`);
    $("#an-run").disabled = true;
    startTask("start_analyze", [ticker, { mode: $("#an-mode").value }], {
      onProgress: m => status(st, `Fetching ${m.label} (${m.i}/${m.n})…`),
      onDone: data => { $("#an-run").disabled = false; state.analyze = data; state.analyzeShowAll = false;
        rememberSessionFund(data); this.render(data); status(st, `Done — ${data.fund}.`); },
      onError: m => { $("#an-run").disabled = false; onErr(st, m); },
    });
  },
  render(d) {
    // Active mode drives the blended value + caveat (never averaged across modes).
    const modeKey = $("#an-mode").value;
    const mode = (d.modes && d.modes[modeKey]) || null;
    const blended = mode ? mode.blended : d.blended_upside;
    const directional = mode ? mode.directional : true;
    // summary cards
    const cov = d.top_n_weight ? d.coverage / d.top_n_weight : null;
    $("#an-cards").innerHTML = "";
    const blendLabel = modeKey === "implied_move" ? "Implied move" : "Blended upside";
    [[blendLabel, directional ? fmt.pct(blended, 1, true) : fmt.pct(blended, 1), `coverage ${fmt.pct(cov)}`, "upside"],
     ["Effective N", fmt.num(d.effective_n, 1), `HHI ${fmt.num(d.hhi, 4)}`, "effective_n"],
     ["Analyzed", fmt.pct(d.top_n_weight), `tail ${fmt.pct(d.unanalyzed_tail)} unanalyzed`, null],
     ["Source", (d.holdings_source || "").split(" ")[0], d.holdings_as_of ? `as of ${d.holdings_as_of}` : "", null]]
     .forEach(([k, v, c, hkey]) => { const m = el("div", "metric"); m.innerHTML = `<span class="v">${v}</span><span class="k">${k}</span><span class="c">${c || ""}</span>`; if (hkey) withHint(m.querySelector(".k"), hkey); $("#an-cards").appendChild(m); });
    const caveat = mode && mode.caveat ? `<div class="caveat">${mode.caveat}</div>` : "";
    const dq = d.data_quality && d.data_quality.line
      ? `<div class="dataquality${d.data_quality.all_ok ? "" : " degraded"}">ⓘ ${d.data_quality.line}</div>` : "";
    $("#an-warnings").innerHTML = dq + (d.warnings || []).map(w => `<div class="warn">⚠ ${w}</div>`).join("") + caveat;
    // table
    const rows = (d.rows_ext || []).map(r => {
      const tr = el("tr");
      tr.appendChild(td((r.symbol || "") + fmt.flagGlyphs(r.flags), "l"));
      tr.appendChild(td(r.name || "—", "l col-lo"));
      tr.appendChild(td(r.sector || "—", "l col-lo"));
      tr.appendChild(td(fmt.pct(r.weight, 2)));
      tr.appendChild(td(fmt.money(r.price)));
      tr.appendChild(td(fmt.money(r.target)));
      tr.appendChild(tdSigned(r.upside));
      tr.appendChild(td((r.target_low != null && r.target_high != null) ? `${fmt.money(r.target_low)}–${fmt.money(r.target_high)}` : "n/a", "col-lo"));
      tr.appendChild(td(fmt.num(r.n_analysts, 0)));
      return tr;
    });
    void rows;   // full row set rebuilt with the show-more split below
    this.renderTable(d);
    this.redraw();
    $("#an-report").disabled = $("#an-pdf").disabled = false;
    // attribution panel (§2): compute for the current window
    $("#an-attribution").classList.remove("hidden");
    this.attribution();
    this.visualAnalytics();               // bubble/matrix maps + allocation panel (§1/§2/§3)
    // turnover panel (§5): revealed, computed on demand (it re-analyzes + reads history)
    $("#an-turnover").classList.remove("hidden");
    $("#an-turnover-body").innerHTML = "";
    $("#an-turnover-chartwrap").style.display = "none";
    status($("#an-turnover-status"), "Click Compute to measure turnover & weight drift.");
  },
  renderTable(d) {
    const all = (d.rows_ext || []).slice().sort((a, b) => (b.weight || 0) - (a.weight || 0));
    const shown = state.analyzeShowAll ? all : all.slice(0, DEFAULT_HOLDING_ROWS);
    const headers = [{ label: "Symbol", cls: "l" }, { label: "Name", cls: "l col-lo" }, { label: "Sector", cls: "l col-lo" },
      { label: "Weight" }, { label: "Price" }, { label: "Target", hint: "target" }, { label: "Upside", hint: "upside" },
      { label: "Dispersion", cls: "col-lo", hint: "dispersion" }, { label: "Analysts", hint: "analyst_coverage" }];
    const trs = shown.map(r => {
      const tr = el("tr");
      const clickable = isAnalyzable(r);
      tr.className = clickable ? "clickable" : "not-clickable";
      if (clickable) { tr.dataset.symbol = r.symbol; tr.tabIndex = 0; tr.setAttribute("role", "button");
        tr.setAttribute("aria-label", `Open detail for ${r.symbol}`); }
      tr.appendChild(td((r.symbol || "") + fmt.flagGlyphs(r.flags), "l"));
      tr.appendChild(td(r.name || "—", "l col-lo"));
      tr.appendChild(td(r.sector || "—", "l col-lo"));
      tr.appendChild(td(fmt.pct(r.weight, 2)));
      tr.appendChild(td(fmt.money(r.price)));
      tr.appendChild(td(fmt.money(r.target)));
      tr.appendChild(tdSigned(r.upside));
      tr.appendChild(td((r.target_low != null && r.target_high != null) ? `${fmt.money(r.target_low)}–${fmt.money(r.target_high)}` : "n/a", "col-lo"));
      tr.appendChild(td(fmt.num(r.n_analysts, 0)));
      return tr;
    });
    const host = $("#an-table"); host.innerHTML = ""; host.appendChild(tableFromRows(headers, trs));
    // show-more + coverage disclosure (§1.1)
    const shownW = shown.reduce((a, r) => a + (r.weight || 0), 0);
    const hiddenN = all.length - shown.length;
    const tailN = d.total_holdings_count ? Math.max(0, d.total_holdings_count - all.length) : 0;
    let note = `top ${shown.length} shown = ${fmt.pct(shownW)} of fund`;
    if (hiddenN > 0) note += `; ${hiddenN} more analyzed`;
    if (tailN > 0 && d.unanalyzed_tail) note += `; ${tailN} more holdings not analyzed = ${fmt.pct(d.unanalyzed_tail)}`;
    const sm = $("#an-showmore"); sm.innerHTML = "";
    sm.appendChild(el("span", "caveat", note + ". "));
    if (all.length > DEFAULT_HOLDING_ROWS) {
      const btn = el("button", "btn ghost small", state.analyzeShowAll ? "Show fewer" : `Show all ${all.length} holdings`);
      btn.addEventListener("click", () => { state.analyzeShowAll = !state.analyzeShowAll; this.renderTable(state.analyze); });
      sm.appendChild(btn);
    }
  },
  attribution() {
    const fund = state.analyze?.fund; if (!fund) return;
    const st = $("#attr-status"); status(st, `Attributing ${$("#attr-window").value} return…`);
    startTask("start_attribution", [fund, { window: $("#attr-window").value }], {
      onProgress: m => status(st, `${m.label}…`),
      onDone: a => { state.attribution = a; renderAttribution($("#attr-body"), a); status(st, ""); },
      onError: m => onErr(st, m),
    });
  },
  visualAnalytics() {
    const fund = state.analyze?.fund; if (!fund) return;
    state.mapKind = state.mapKind || "bubble";
    $("#an-maps").classList.remove("hidden");
    const st = $("#map-status"); status(st, "Building holdings maps…");
    startTask("start_visual_analytics", [fund, { y_axis: $("#map-yaxis").value }], {
      onProgress: m => status(st, `${m.label}…`),
      onDone: v => { state.visual = v; status(st, ""); this.renderMap();
        if (v.active) { $("#an-active").classList.remove("hidden"); renderActive($("#an-active-body"), v.active); } },
      onError: m => onErr(st, m),
    });
  },
  renderMap() {
    const v = state.visual; if (!v) return;
    const kind = state.mapKind || "bubble";
    const pick = sym => openHolding(v.fund, sym);
    if (kind === "matrix") {
      const m = v.quality_matrix;
      $("#map-caveat").textContent = m.available ? m.caveat : (m.reason || "unavailable");
      if (m.available) charts.matrixChart("an-map-chart", m, pick);
      else charts.destroy("an-map-chart");
    } else {
      $("#map-caveat").textContent = `${v.bubble_map.subtitle}. ${v.bubble_map.caveat}`;
      charts.bubbleChart("an-map-chart", v.bubble_map, pick);
    }
  },
  redraw() { if (state.analyze) charts.upsideChart("an-chart", state.analyze.rows_ext || []); },
};

// ---- Compare ---------------------------------------------------------------
Views.compare = {
  init() { $("#cmp-run").addEventListener("click", () => this.run()); },
  run() {
    const a = $("#cmp-a").value.trim(), b = $("#cmp-b").value.trim();
    if (!a || !b) return;
    const st = $("#cmp-status"); status(st, `Comparing ${a} vs ${b}…`); $("#cmp-run").disabled = true;
    startTask("start_compare", [a, b], {
      onDone: d => { $("#cmp-run").disabled = false; state.compare = d; this.render(d); status(st, "Done."); },
      onError: m => { $("#cmp-run").disabled = false; onErr(st, m); },
    });
  },
  render(d) {
    $("#cmp-headline").textContent = `${d.fund_a} and ${d.fund_b} share ${fmt.pct(d.weighted_overlap)} of portfolio weight across ${d.n_shared} common holdings`;
    $("#cmp-caveat").innerHTML = d.depth_caveat ? `<div class="warn">⚠ ${d.depth_caveat}</div>` : "";
    const rows = (d.shared || []).map(([sym, wa, wb, c]) => { const tr = el("tr");
      tr.appendChild(td(sym, "l")); tr.appendChild(td(fmt.pct(wa, 2))); tr.appendChild(td(fmt.pct(wb, 2))); tr.appendChild(td(fmt.pct(c, 2))); return tr; });
    const host = $("#cmp-table"); host.innerHTML = "";
    host.appendChild(tableFromRows([{ label: "Symbol", cls: "l" }, { label: `w(${d.fund_a})` }, { label: `w(${d.fund_b})` }, { label: "Overlap" }], rows));
    this.redraw();
  },
  redraw() { if (state.compare) charts.overlapChart("cmp-chart", state.compare.shared || [], state.compare.fund_a, state.compare.fund_b); },
};

// ---- History ---------------------------------------------------------------
Views.history = {
  async init() { $("#hist-fund").addEventListener("change", () => this.load()); await this.refresh(); },
  async onShow() { await this.refresh(); },
  async refresh() {
    const r = await call("history_funds");
    const funds = (r && r.ok) ? r.data : [];
    const sel = $("#hist-fund");
    const cur = sel.value;
    sel.innerHTML = funds.length ? funds.map(f => `<option>${f}</option>`).join("") : `<option>(no history yet)</option>`;
    if (funds.includes(cur)) sel.value = cur;
    if (funds.length) this.load();
    else { $("#hist-empty").classList.remove("hidden"); }
  },
  async load() {
    const fund = $("#hist-fund").value;
    if (!fund || fund.startsWith("(")) return;
    $("#hist-empty").classList.add("hidden");
    const r = await call("history_runs", fund);
    const runs = (r && r.ok) ? r.data : [];
    state.history = runs;
    const rows = runs.slice().reverse().map(run => { const tr = el("tr");
      tr.appendChild(td((run.ts_utc || "").slice(0, 16).replace("T", " "), "l"));
      tr.appendChild(tdSigned(run.blended_upside)); tr.appendChild(td(fmt.pct(run.coverage))); tr.appendChild(td(run.depth_desc || "—", "l col-lo")); return tr; });
    const host = $("#hist-table"); host.innerHTML = "";
    host.appendChild(tableFromRows([{ label: "Date", cls: "l" }, { label: "Blend" }, { label: "Coverage" }, { label: "Depth", cls: "l col-lo" }], rows));
    this.redraw();
  },
  redraw() { if (state.history) charts.historyChart("hist-chart", state.history); },
};

// ---- Signals ---------------------------------------------------------------
Views.signals = {
  init() { $("#sig-run").addEventListener("click", () => this.run()); },
  run() {
    const t = $("#sig-ticker").value.trim(); if (!t) return;
    const st = $("#sig-status"); status(st, `Scoring ${t.toUpperCase()}…`); $("#sig-run").disabled = true;
    startTask("start_signals", [t, {}], {
      onProgress: m => status(st, `Signals: ${m.label} (${m.i}/${m.n})…`),
      onDone: d => { $("#sig-run").disabled = false; state.signals = d; this.render(d); status(st, d.available ? `Source: ${d.source}` : (d.reason || "unavailable")); },
      onError: m => { $("#sig-run").disabled = false; onErr(st, m); },
    });
  },
  render(d) {
    if (!d.available) { $("#sig-cards").innerHTML = ""; $("#sig-table").innerHTML = `<div class="caveat">${d.reason || "Signals unavailable — add an FMP key or leave it to the free Yahoo source."}</div>`; return; }
    const ru = d.rollup || {};
    $("#sig-cards").innerHTML = "";
    [["Avg percentile", ru.avg_percentile != null ? fmt.ordinal(ru.avg_percentile) : "n/a", "within fund"],
     ["Insider buying", String(ru.insider_buying_count || 0), "holdings"],
     ["Rising 13F", String(ru.institutional_rising_count || 0), "holdings"],
     ["Bullish consensus", String(ru.bullish_consensus_count || 0), "holdings"]]
     .forEach(([k, v, c]) => { const m = el("div", "metric"); m.innerHTML = `<span class="v">${v}</span><span class="k">${k}</span><span class="c">${c}</span>`; $("#sig-cards").appendChild(m); });
    const scores = Object.values(d.scores || {}).sort((a, b) => (b.percentile || 0) - (a.percentile || 0));
    const rows = [];
    scores.forEach(s => {
      const tr = el("tr");
      tr.appendChild(td(s.symbol, "l")); tr.appendChild(td(fmt.num(s.percentile, 0))); tr.appendChild(td(fmt.num(s.composite)));
      const comps = (s.components || []).map(c => c.available && c.score != null ? `${c.key} ${c.score >= 0 ? "+" : ""}${c.score.toFixed(2)}×${Math.round((s.weights_used?.[c.key] || 0) * 100)}%` : `${c.key} n/a`).join(" · ");
      tr.appendChild(td(comps, "l col-lo")); rows.push(tr);
    });
    const host = $("#sig-table"); host.innerHTML = "";
    host.appendChild(tableFromRows([{ label: "Symbol", cls: "l" }, { label: "Pctile" }, { label: "Composite" }, { label: "Components (score×weight)", cls: "l col-lo" }], rows));
    this.redraw();
  },
  redraw() { if (state.signals?.scores) charts.signalsChart("sig-chart", state.signals.scores); },
};

// ---- Screener --------------------------------------------------------------
Views.screener = {
  _needConfirm: false,
  init() {
    $("#scr-run").addEventListener("click", () => this.run(this._needConfirm));
    // delegated: header clicks re-sort the already-fetched result set, no round-trip
    $("#scr-table").addEventListener("click", e => {
      const th = e.target.closest("th[data-sort]"); if (th) this.sort(th.dataset.sort);
    });
  },
  criteria() { return {
    insider_buying: $("#scr-insider").checked, inst_rising: $("#scr-inst").checked,
    upside_min_pct: $("#scr-upside").value || null, percentile_min: $("#scr-pctile").value || null,
    sort: "composite" }; },
  run(confirm) {
    const funds = $("#scr-funds").value.replace(/,/g, " ").split(/\s+/).filter(Boolean);
    if (!funds.length) { status($("#scr-status"), "Enter at least one fund.", true); return; }
    const st = $("#scr-status"); status(st, "Screening…"); $("#scr-run").disabled = true;
    startTask("start_screen", [funds, this.criteria(), confirm], {
      onProgress: m => status(st, `Signals: ${m.label} (${m.i}/${m.n})…`),
      onDone: d => { $("#scr-run").disabled = false;
        if (!d.available) {
          if (d.over_budget) { this._needConfirm = true; $("#scr-run").textContent = "Confirm run";
            status(st, `${d.reason} Click again to confirm.`, true); }
          else status(st, d.reason, true); return; }
        this._needConfirm = false; $("#scr-run").textContent = "Run screen";
        state.screener = d; this._sortField = null; this.render(d);
        status(st, `${d.matched} of ${d.universe_size} match (${d.actual_calls || 0} FMP calls).`); },
      onError: m => { $("#scr-run").disabled = false; onErr(st, m); },
    });
  },
  render(d) {
    const rows = (d.rows || []).map(r => { const tr = el("tr");
      tr.appendChild(td(r.symbol, "l")); tr.appendChild(td((r.funds || []).join("+"), "l col-lo"));
      tr.appendChild(td(fmt.pct(r.aggregate_weight, 2))); tr.appendChild(tdSigned(r.upside));
      tr.appendChild(td(fmt.num(r.percentile, 0))); tr.appendChild(td(fmt.num(r.insider)));
      tr.appendChild(td(fmt.num(r.institutional))); tr.appendChild(td(r.sector || "—", "l col-lo")); return tr; });
    const host = $("#scr-table"); host.innerHTML = "";
    host.appendChild(tableFromRows([{ label: "Symbol", cls: "l" }, { label: "Funds", cls: "l col-lo" },
      { label: "Agg wt", sort: "aggregate_weight" }, { label: "Upside", sort: "upside" },
      { label: "Pctile", sort: "percentile" }, { label: "Insider", sort: "insider" },
      { label: "Inst", sort: "institutional" }, { label: "Sector", cls: "l col-lo" }], rows));
  },
  sort(field) { if (!state.screener) return; state.screener.rows = fmt.sortRows(state.screener.rows, field); this.render(state.screener); },
};

// ---- "why this benchmark?" trace ------------------------------------------
const FLAG_LABELS = {
  UNRESOLVED: "no metadata resolved — total-market fallback (never large-cap)",
  UNVALIDATED: "too little return history to validate empirically",
  METADATA_CONFLICT: "fund returns track a different-region index than metadata implies",
  AUTO_SWITCH: "benchmark switched empirically to the best-fitting candidate",
  PROXY_GAP: "the proxy approximates the stated index (no exact single-ETF match)",
  UNSUPPORTED_ASSET_CLASS: "bond/allocation mandate — equity relative metrics suppressed",
};

function renderBenchmarkTrace(host, payload) {
  const r = (payload && payload.resolution) || {};
  host.innerHTML = "";
  const h = el("h3", null, "Why this benchmark?");
  host.appendChild(h);
  const src = el("div", "caveat");
  src.innerHTML = `Category: <b>${payload.category || "(none)"}</b> · region <b>${r.region}</b> `
    + `<span class="pill">${r.region_source}</span> · tier <b>${r.tier || "—"}</b> `
    + `<span class="pill">${r.tier_source}</span> · style <b>${r.style || "—"}</b> `
    + `<span class="pill">${r.style_source}</span>`;
  host.appendChild(src);
  const choice = el("div", "headline");
  choice.innerHTML = `→ ${r.primary} <span class="ctx">(${r.primary_name})</span>`
    + (r.validated ? ` <span class="pill">validated</span>` : "")
    + (r.stated ? ` · stated ${r.stated}` : "")
    + (r.secondary ? ` · context ${r.secondary}` : "");
  host.appendChild(choice);
  (r.flags || []).forEach(f => {
    const chip = el("div", "warn", `⚠ <b>${f}</b> — ${FLAG_LABELS[f] || ""}`);
    host.appendChild(chip);
  });
  (r.disclosures || []).forEach(line => host.appendChild(el("div", "caveat", line)));
  // candidate R²/TE table (the evidence)
  const scored = (r.candidates || []).filter(c => c.r_squared != null).slice(0, 8);
  if (scored.length) {
    const rows = scored.map(c => {
      const tr = el("tr");
      tr.appendChild(td(c.symbol, "l"));
      tr.appendChild(td(c.index_name || "—", "l col-lo"));
      tr.appendChild(td(fmt.num(c.r_squared, 2)));
      tr.appendChild(td(c.tracking_error != null ? fmt.pct(c.tracking_error, 1) : "—"));
      tr.appendChild(td(String(c.observations)));
      tr.appendChild(td(c.plausible ? "near" : "far", "col-lo"));
      return tr;
    });
    host.appendChild(tableFromRows(
      [{ label: "Proxy", cls: "l" }, { label: "Index", cls: "l col-lo" }, { label: "R²" },
       { label: "Tracking err" }, { label: "Obs" }, { label: "Fit", cls: "col-lo" }], rows));
  }
}

// ---- Portfolio (v6: Markowitz/CAPM from a CSV) -----------------------------
Views.portfolio = {
  init() {
    $("#pf-file").addEventListener("change", () => { $("#pf-run").disabled = !$("#pf-file").files.length; });
    $("#pf-run").addEventListener("click", () => this.run());
  },
  run() {
    const file = $("#pf-file").files[0];
    if (!file) return;
    const st = $("#pf-status"); status(st, `Reading ${file.name}…`); $("#pf-run").disabled = true;
    const reader = new FileReader();
    reader.onload = () => {
      status(st, "Analyzing portfolio — fetching market data…");
      const opts = { window: $("#pf-window").value, freq: $("#pf-freq").value,
        allow_shorts: $("#pf-shorts").value === "true" };
      startTask("start_portfolio", [reader.result, opts], {
        onProgress: m => status(st, `${m.label}…`),
        onDone: d => { $("#pf-run").disabled = false;
          if (!d.ok) { status(st, d.error || "analysis failed", true); return; }
          state.portfolio = d; this.render(d); status(st, `Done — ${d.provenance.observations} ${d.provenance.frequency} obs.`); },
        onError: m => { $("#pf-run").disabled = false; onErr(st, m); },
      });
    };
    reader.readAsText(file);
  },
  render(d) {
    $("#pf-disclaimer").textContent = d.compliance.portfolio;
    const p = d.portfolio, prov = d.provenance;
    $("#pf-cards").innerHTML = "";
    [["Return (ann.)", fmt.pct(p.mean_annual, 1, true), `vol ${fmt.pct(p.std_annual)}`],
     ["Sharpe", fmt.num(p.sharpe, 2), `β ${fmt.num(p.beta, 2)} vs ${prov.market_proxy}`],
     ["Effective N", fmt.num(p.effective_n, 1), `${d.assets.length} holdings`],
     ["Shrinkage", fmt.num(prov.shrinkage_intensity, 2), `cond ${fmt.num(prov.condition_number, 0)}`]]
     .forEach(([k, v, c]) => { const m = el("div", "metric"); m.innerHTML = `<span class="v">${v}</span><span class="k">${k}</span><span class="c">${c}</span>`; $("#pf-cards").appendChild(m); });
    // per-asset table (weight editable → live what-if)
    const rows = d.assets.map((a, i) => { const tr = el("tr");
      const w = el("td"); const inp = el("input"); inp.type = "number"; inp.step = "0.01"; inp.value = (a.weight).toFixed(3);
      inp.style.width = "64px"; inp.dataset.i = i; inp.addEventListener("input", () => this.whatif());
      w.appendChild(inp); tr.appendChild(td(a.ticker, "l")); tr.appendChild(w);
      tr.appendChild(td(fmt.pct(a.mean_annual, 1, true) + " ±" + fmt.pct(a.se_annual)));
      tr.appendChild(td(fmt.pct(a.sigma_annual))); tr.appendChild(td(fmt.num(a.beta, 2)));
      tr.appendChild(td(fmt.num(a.sharpe, 2))); return tr; });
    const host = $("#pf-assets"); host.innerHTML = "";
    host.appendChild(tableFromRows([{ label: "Ticker", cls: "l" }, { label: "Weight" },
      { label: "μ ±SE" }, { label: "σ" }, { label: "β" }, { label: "Sharpe" }], rows));
    // named portfolios
    const ppy = d.whatif_inputs.periods_per_year, sq = Math.sqrt(ppy);
    const nn = d.named_portfolios;
    const nrows = ["current", "mvp", "tangency", "equal_weight"].map(k => { const q = nn[k]; const tr = el("tr");
      tr.appendChild(td({ current: "Current", mvp: "Minimum-variance", tangency: "Tangency (max-Sharpe)", equal_weight: "Equal weight" }[k], "l"));
      tr.appendChild(td(fmt.pct(q.mean * ppy, 1, true))); tr.appendChild(td(fmt.pct(q.std * sq)));
      tr.appendChild(td(fmt.num(q.sharpe, 2))); return tr; });
    $("#pf-named").innerHTML = "<h3>Named portfolios</h3>";
    $("#pf-named").appendChild(tableFromRows([{ label: "Portfolio", cls: "l" }, { label: "Return" }, { label: "Vol" }, { label: "Sharpe" }], nrows));
    $("#pf-named").appendChild(el("div", "caveat", d.compliance.tangency_caveat));
    if (d.efficiency_gap.line) $("#pf-named").appendChild(el("div", "caveat", d.efficiency_gap.line));
    // what-if panel + look-through
    const wf = $("#pf-whatif"); wf.classList.remove("hidden");
    wf.innerHTML = `<h3>${d.compliance.change_list_title.replace("Changes required to reach this hypothetical allocation", "What-if")}</h3>` +
      `<div class="caveat">${d.compliance.whatif}</div><div id="pf-whatif-out" class="status"></div>`;
    this.renderLookthrough(d.look_through);
    this.redraw();
  },
  whatif() {
    const d = state.portfolio; if (!d) return;
    const wi = d.whatif_inputs;
    const w = [...$("#pf-assets").querySelectorAll("input[type=number]")].map(x => parseFloat(x.value) || 0);
    // μV = m·w, σ²V = wCwᵀ, βV = Σ wᵢβᵢ  (renormalized) — pure client-side (§6.1)
    const s = w.reduce((a, b) => a + b, 0) || 1;
    const wn = w.map(x => x / s);
    const mu = wn.reduce((acc, wi_, i) => acc + wi_ * wi.m[i], 0);
    let varv = 0; for (let i = 0; i < wn.length; i++) for (let j = 0; j < wn.length; j++) varv += wn[i] * wn[j] * wi.C[i][j];
    const sd = Math.sqrt(Math.max(varv, 0));
    const beta = wn.reduce((acc, wi_, i) => acc + wi_ * (wi.betas[i] || 0), 0);
    const ppy = wi.periods_per_year, sh = sd > 0 ? (mu - wi.rf_period) / sd : null;
    $("#pf-whatif-out").innerHTML = `Return ${fmt.pct(mu * ppy, 1, true)} · vol ${fmt.pct(sd * Math.sqrt(ppy))} · `
      + `Sharpe ${fmt.num(sh, 2)} · β ${fmt.num(beta, 2)} · raw weight sum ${fmt.num(s, 2)} (auto-normalized)`;
  },
  renderLookthrough(lt) {
    const host = $("#pf-lookthrough"); host.innerHTML = "";
    if (!lt) return;
    host.appendChild(el("h3", null, "Fund look-through — what you actually own"));
    host.appendChild(el("div", "caveat", `Line-item effective N ${fmt.num(lt.line_item_effective_n, 1)} vs `
      + `look-through ${fmt.num(lt.look_through_effective_n, 1)} — the diversification illusion.`));
    const rows = (lt.exposures || []).slice(0, 15).map(e => { const tr = el("tr");
      const src = e.sources.sort((a, b) => b.weight - a.weight).map(s => `${fmt.pct(s.weight)} ${s.source === "direct" ? "direct" : "via " + s.source}`).join(" + ");
      tr.appendChild(td(e.symbol, "l")); tr.appendChild(td(fmt.pct(e.total_weight))); tr.appendChild(td(src, "l col-lo")); return tr; });
    host.appendChild(tableFromRows([{ label: "Underlying", cls: "l" }, { label: "Total" }, { label: "Breakdown", cls: "l col-lo" }], rows));
  },
  redraw() { if (state.portfolio) charts.frontierChart("pf-frontier", state.portfolio); },
};

// ---- return attribution panel (§2) -----------------------------------------
function renderAttribution(host, a) {
  host.innerHTML = "";
  const fr = a.fund_window_return;
  host.appendChild(el("div", "caveat",
    `Fund return over ${a.window}: ${fmt.pct(fr, 1, true)}. ${a.caveat}`));
  const list = (title, items, sign) => {
    const wrap = el("div"); wrap.appendChild(el("h4", null, title));
    const rows = items.map(c => { const tr = el("tr");
      tr.appendChild(td(c.symbol, "l"));
      tr.appendChild(tdSigned(c.contribution));
      tr.appendChild(td(fmt.pct(c.window_return, 1, true), "col-lo"));
      tr.appendChild(td(c.upside != null ? fmt.pct(c.upside, 1, true) : "—"));  // forward
      return tr; });
    wrap.appendChild(tableFromRows([{ label: "Symbol", cls: "l" }, { label: "Contribution" },
      { label: "Return", cls: "col-lo" }, { label: "Upside (fwd)" }], rows));
    return wrap;
  };
  const split = el("div", "split");
  split.appendChild(list(cap(a.contributor_label), a.top_contributors));
  split.appendChild(list(cap(a.detractor_label), a.top_detractors));
  host.appendChild(split);
  host.appendChild(el("div", "caveat",
    `Backward (contribution, past ${a.window}) vs forward (analyst upside) shown side by side — neither is advice.`));
}
function cap(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }

// ---- allocation vs benchmark + fees panel (§3) -----------------------------
function renderActive(host, a) {
  host.innerHTML = "";
  host.appendChild(el("div", "headline", a.summary_line));
  if (a.active_share != null)
    host.appendChild(el("div", "sub", `Active share ${fmt.pct(a.active_share)} — ${a.active_share_read} `
      + `(0% = identical, 100% = no overlap).`));
  const fd = a.fee_drag;
  if (fd) host.appendChild(el("div", "caveat", fd.illustration_note));
  const tbl = (title, items) => {
    const w = el("div"); w.appendChild(el("h4", null, title));
    const rows = items.slice(0, 10).map(x => { const tr = el("tr");
      tr.appendChild(td(x.symbol, "l")); tr.appendChild(tdSigned(x.active_weight, 2));
      tr.appendChild(td(fmt.pct(x.w_fund, 2), "col-lo")); tr.appendChild(td(fmt.pct(x.w_benchmark, 2), "col-lo")); return tr; });
    w.appendChild(tableFromRows([{ label: "Symbol", cls: "l" }, { label: "Active (pp)" },
      { label: "Fund", cls: "col-lo" }, { label: "Bench", cls: "col-lo" }], rows));
    return w;
  };
  const split = el("div", "split");
  split.appendChild(tbl("Top overweights", a.overweights || []));
  split.appendChild(tbl("Top underweights", a.underweights || []));
  host.appendChild(split);
  (a.caveats || []).forEach(c => host.appendChild(el("div", "sub", c)));
}

// ---- holding detail modal (§3) ---------------------------------------------
function initHoldingModal() {
  if (initHoldingModal._done) return; initHoldingModal._done = true;
  const overlay = $("#holding-modal");
  const close = () => { overlay.classList.add("hidden"); state.holdingOpen = null; charts.destroyDetail(); };
  $("#hd-close").addEventListener("click", close);
  overlay.addEventListener("click", e => { if (e.target === overlay) close(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !overlay.classList.contains("hidden")) close(); });
  window.__closeHolding = close;
}

// session funds analyzed this run → cross-fund context (§3.6)
const sessionFunds = {};   // fund -> {symbol: weight}
function rememberSessionFund(d) {
  sessionFunds[d.fund] = Object.fromEntries((d.rows_ext || []).filter(r => r.symbol).map(r => [r.symbol, r.weight]));
}
function crossFundFor(fund, symbol) {
  const funds = Object.keys(sessionFunds).filter(f => f !== fund
    && Object.keys(sessionFunds[f]).some(s => s.toUpperCase() === symbol.toUpperCase()));
  return funds.length ? { funds, combined_exposure: null } : null;
}

function openHolding(fund, symbol) {
  const overlay = $("#holding-modal"), body = $("#hd-body");
  const window_ = (state.analyze && state.analyze.mode) || "1Y";
  const key = `${fund}:${symbol}:${window_}`;
  overlay.classList.remove("hidden");
  state.holdingOpen = symbol;
  const cached = holdingCache.get(key);
  if (cached) { renderHoldingDetail(body, cached); return; }   // instant reopen
  body.innerHTML = `<div class="hd-head"><b>${symbol}</b></div><div class="status">Loading ${symbol}…</div>`;
  // start on the "holding" channel — a newer open supersedes this one (stale guard, §3.7)
  startTask("start_holding_detail", [fund, symbol, { cross_fund: crossFundFor(fund, symbol) }], {
    onProgress: m => { if (state.holdingOpen === symbol) body.querySelector(".status").textContent = `${m.label}…`; },
    onDone: d => {
      holdingCache.set(key, d);
      if (state.holdingOpen === symbol) renderHoldingDetail(body, d);   // ignore if user switched
    },
    onError: m => { if (state.holdingOpen === symbol) body.innerHTML = `<div class="status err">${fmt.errorHint(m.kind, m.error || "error")}</div>`; },
  });
}

function renderHoldingDetail(body, d) {
  body.innerHTML = "";
  const head = el("div", "hd-head");
  head.innerHTML = `<b>${d.symbol}</b> <span class="sub">${d.name || ""}</span>`
    + `<span class="pill">${d.sector || "—"}</span>`;
  const stockBtn = el("button", "btn ghost small", "Export stock report");
  stockBtn.style.marginLeft = "8px";
  stockBtn.addEventListener("click", () => {
    switchTab("stock"); $("#st-ticker").value = d.symbol;
    $("#holding-modal").classList.add("hidden"); runStockReport(d.symbol);
  });
  head.appendChild(stockBtn);
  body.appendChild(head);
  body.appendChild(el("div", "sub", `weight in ${d.fund_symbol} ${fmt.pct(d.weight_in_fund, 2)} · `
    + `price ${fmt.money(d.price)} · as of ${d.as_of || "n/a"}`));
  if (!d.analyzable) { body.appendChild(el("div", "caveat", (d.caveats || [])[0] || "No analysis available.")); return; }

  // analyst view + dispersion bar (§3.2)
  const analyst = block("Analyst view (third-party opinion, backward-looking targets)");
  analyst.appendChild(kv([["Target", `${fmt.money(d.target)} (${d.target_stat || "—"})`],
    ["Upside", fmt.pct(d.upside, 1, true)], ["Analysts", fmt.num(d.n_analysts, 0)],
    ["Dispersion", d.dispersion != null ? fmt.pct(d.dispersion) : "—"],
    ["Flags", (d.flags || []).join(", ") || "none"]]));
  if (d.target_low != null && d.target_high != null && d.price) analyst.appendChild(dispersionBar(d));
  body.appendChild(analyst);

  // sensitivity (§3.4)
  const sens = block("Sensitivity (how it moved vs fund/market — past, not a forecast)");
  sens.appendChild(kv([["β vs fund", `${fmt.num(d.beta_to_fund)} (R² ${fmt.num(d.r2_to_fund)})`],
    ["β vs " + (d.benchmark_symbol || "mkt"), `${fmt.num(d.beta_to_benchmark)} (R² ${fmt.num(d.r2_to_benchmark)})`],
    ["Volatility", fmt.pct(d.volatility_annual)]]));
  body.appendChild(sens);

  // price history rebased + contribution (§3.3)
  const hist = block(`Price history vs fund & benchmark (rebased, ${d.window})`);
  const wrap = el("div", "chart-wrap"); wrap.style.minHeight = "260px";
  const cv = el("canvas"); cv.id = "hd-chart"; wrap.appendChild(cv); hist.appendChild(wrap);
  hist.appendChild(el("div", "sub", `Contribution to ${d.fund_symbol} over ${d.window}: `
    + `${fmt.pct(d.contribution, 1, true)} (return ${fmt.pct(d.window_return, 1, true)} × weight)`));
  body.appendChild(hist);

  // fundamentals (§3.5, reuse-only)
  const fund = block("Fundamentals");
  if (d.fundamentals) {
    const f = d.fundamentals;
    fund.appendChild(kv([["P/E", fmt.num(f.pe)], ["ROE", fmt.num(f.roe)],
      ["Net margin", fmt.num(f.net_margin)], ["D/E", fmt.num(f.debt_equity)],
      ["Fwd P/E", fmt.num(d.forward_pe)], ["Market cap", fmt.money(d.market_cap, 0)]]));
  } else {
    fund.appendChild(kv([["Fwd P/E", fmt.num(d.forward_pe)], ["Trailing P/E", fmt.num(d.trailing_pe)],
      ["Market cap", fmt.money(d.market_cap, 0)]]));
    if (d.fundamentals_note) fund.appendChild(el("div", "sub", d.fundamentals_note));
  }
  body.appendChild(fund);

  // cross-fund context (§3.6)
  if (d.also_held_in && d.also_held_in.length) {
    const cf = block("Cross-fund exposure");
    cf.appendChild(el("div", "sub", `You also hold ${d.symbol} via ${d.also_held_in.join(", ")} — `
      + `combined exposure ${fmt.pct(d.combined_exposure, 2)}.`));
    body.appendChild(cf);
  }
  (d.caveats || []).forEach(c => body.appendChild(el("div", "caveat", c)));
  if (d.rebased) charts.detailChart("hd-chart", d.rebased);
}

function block(title) { const b = el("div", "hd-block"); b.appendChild(el("h4", null, title)); return b; }
function kv(pairs) {
  const d = el("div", "hd-kv");
  pairs.forEach(([k, v]) => { const s = el("span"); s.innerHTML = `${k}: <b>${v}</b>`; d.appendChild(s); });
  return d;
}
function dispersionBar(d) {
  const lo = d.target_low, hi = d.target_high, med = d.target, px = d.price;
  const min = Math.min(lo, px) * 0.95, max = Math.max(hi, px) * 1.05, span = max - min || 1;
  const pos = v => `${((v - min) / span) * 100}%`;
  const bar = el("div", "dispersion-bar");
  bar.innerHTML = `<i style="left:${pos(lo)};right:calc(100% - ${pos(hi)})"></i>`
    + `<u style="left:${pos(med)};background:var(--accent)" title="median target"></u>`
    + `<u style="left:${pos(px)};background:var(--ink)" title="current price"></u>`;
  return bar;
}

// ---- export (report / pdf) -------------------------------------------------
async function exportReport(fund, format, statusNode) {
  if (!fund) return;
  const ext = format === "pdf" ? "pdf" : "html";
  const dlg = await call("save_dialog", `${fund}_report.${ext}`);
  if (!dlg || !dlg.ok || !dlg.data) return;
  status(statusNode, `Building ${format.toUpperCase()} report…`);
  startTask("start_export", [fund, format, dlg.data], {
    onProgress: m => status(statusNode, `Report: ${m.label}…`),
    onDone: async d => {
      if (!d.available) { status(statusNode, d.reason || "export failed", true); return; }
      const path = d.pdf?.path || d.pdf?.html_path || d.html_path;
      status(statusNode, d.pdf && !d.pdf.path ? `PDF engine unavailable — HTML written to ${path}. Open it and print to PDF.` : `Written to ${path}.`);
      if (path) await call("open_path", path);
    },
    onError: m => onErr(statusNode, m),
  });
}

// ---- holdings changes & turnover (§5) --------------------------------------

function runTurnover(fund) {
  if (!fund) return;
  const st = $("#an-turnover-status"), body = $("#an-turnover-body");
  status(st, `Measuring turnover for ${fund.toUpperCase()}… (re-analyzes and reads snapshot history)`);
  body.innerHTML = "";
  $("#an-turnover-chartwrap").style.display = "none";
  startTask("start_turnover", [fund, {}], {
    onProgress: m => status(st, `${m.label}…`),
    onDone: d => { status(st, ""); renderTurnover(body, d.turnover || {}); },
    onError: m => status(st, fmt.errorHint(m.kind, m.error || "error"), true),
  });
}

function renderTurnover(host, t) {
  const pct = x => (x == null ? "n/a" : `${(x * 100).toFixed(1)}%`);
  const rows = [];
  const asOf = t.reported_as_of ? ` (as of ${t.reported_as_of})` : "";
  rows.push(`<p><b>Reported annual turnover:</b> ${t.reported_read || "not reported"}${asOf}.</p>`);

  if (t.tier === "snapshot-derived" && t.latest) {
    const lt = t.latest;
    const atv = lt.annualized ? lt.active_turnover_annualized : lt.active_turnover;
    rows.push(`<p class="sub">Interval: ${lt.interval_label} · ${lt.depth_note}</p>`);
    rows.push(`<div class="grid">
      ${metric(pct(atv), "Active turnover (annualized)", "manager trading, beyond price")}
      ${metric(pct(lt.passive_drift), "Passive drift", "market movement alone")}
      ${metric(lt.stability == null ? "n/a" : lt.stability.toFixed(2), "Weight persisted", "prior weight still held")}
      ${metric(`${(lt.entries || []).length} / ${(lt.exits || []).length}`, "Entries / exits",
               `+${pct(lt.entry_weight)} / −${pct(lt.exit_weight)}`)}
    </div>`);
    if (lt.unattributable_weight) rows.push(`<p class="caveat">Unattributable: ${pct(lt.unattributable_weight)} of prior weight lacked interval price data — excluded from the split.</p>`);
    rows.push(turnoverMovesTable("Largest active increases", lt.top_increases || [], pct));
    rows.push(turnoverMovesTable("Largest active decreases", lt.top_decreases || [], pct));
    rows.push(`<p>${t.conclusion || ""}</p>`);
  } else {
    rows.push(`<p class="sub">${t.insufficient_state || ""}</p>`);
  }
  rows.push(`<div class="caveat">${t.methodology || ""}</div>`);
  host.innerHTML = rows.join("");
  // entries/exits/top-moves click through to holding detail (§5)
  host.querySelectorAll("tr.clickable[data-symbol]").forEach(tr =>
    tr.addEventListener("click", () => openHolding(state.analyze.fund, tr.dataset.symbol)));
  // live turnover-over-time chart (active vs passive per interval)
  const usable = (t.intervals || []).filter(it => !it.skipped && it.active_turnover != null);
  if (usable.length) {
    $("#an-turnover-chartwrap").style.display = "";
    charts.turnoverChart("an-turnover-chart", usable);
  }
}

function turnoverMovesTable(title, moves, pct) {
  if (!moves.length) return "";
  const body = moves.map(m =>
    `<tr class="clickable" data-symbol="${m.symbol}"><td>${m.symbol}</td><td class="num">${pct(m.active)}</td></tr>`).join("");
  return `<table class="mini"><thead><tr><th>${title}</th><th>Active Δ</th></tr></thead><tbody>${body}</tbody></table>`;
}

function metric(value, label, ctx) {
  return `<div class="metric"><span class="value">${value}</span><span class="label">${label}</span>${ctx ? `<span class="ctx">${ctx}</span>` : ""}</div>`;
}

// ---- per-stock report (§11) -----------------------------------------------

function runStockReport(ticker) {
  if (!ticker) return;
  const st = $("#st-status"), host = $("#st-host"), exp = $("#st-export");
  exp.disabled = true; host.style.display = "none";
  status(st, `Building stock report for ${ticker.toUpperCase()}…`);
  startTask("stock_report", [ticker], {
    onProgress: m => status(st, `${m.label}…`),
    onDone: d => {
      if (d.redirect) {           // fund/ETF entered → switch to the fund report
        status(st, d.reason || "Redirecting to the fund report…");
        switchTab("analyze"); $("#an-ticker").value = d.ticker; $("#an-run").click();
        return;
      }
      state.stockSymbol = d.symbol; state.stockHtml = d.html;
      host.srcdoc = d.html; host.style.display = "block"; exp.disabled = false;
      status(st, d.degraded ? "Reduced report — no data-provider (FMP) key configured." : "");
    },
    onError: m => status(st, fmt.errorHint(m.kind, m.error || "error"), true),
  });
}

async function exportStock(symbol, format, node) {
  if (!symbol) return;
  const dlg = await call("save_dialog", `${symbol}_stock_report.html`);
  if (!dlg || !dlg.ok || !dlg.data) return;
  status(node, "Exporting…");
  startTask("start_stock_export", [symbol, format, dlg.data], {
    onProgress: m => status(node, `${m.label}…`),
    onDone: w => {
      const path = w.html_path || (w.pdf && (w.pdf.path || w.pdf.html_path));
      status(node, path ? `Written to ${path}.` : "Export complete.");
      if (path) call("open_path", path);
    },
    onError: m => status(node, fmt.errorHint(m.kind, m.error || "error"), true),
  });
}

window.runStockReport = runStockReport;   // used by the holding-detail button

window.addEventListener("DOMContentLoaded", boot);
