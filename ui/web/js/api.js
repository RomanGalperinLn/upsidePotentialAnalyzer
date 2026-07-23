// Bridge client. Wraps window.pywebview.api and the async push protocol.
//
// The backend's async methods (start_analyze, start_compare, …) return
// {task_id, channel} immediately and stream {type: progress|done|error} via
// window.__bridge.push(). This module routes each channel's stream to the
// callbacks registered for the *current* task, dropping superseded ones — the
// client half of the run-id guard (the backend also drops stale pushes).
//
// In a normal browser (no pywebview) it falls back to a mock so the UI can be
// developed and iterated without rebuilding the app (dev workflow §9.6).

const channels = new Map(); // channel -> { taskId, handlers }

// Backend calls this via evaluate_js. It is the ONLY entry from Python.
window.__bridge = {
  push(msg) {
    const ch = channels.get(msg.channel);
    if (!ch || ch.taskId !== msg.task_id) return; // stale / superseded — drop
    const h = ch.handlers;
    if (msg.type === "progress") h.onProgress && h.onProgress(msg);
    else if (msg.type === "done") { h.onDone && h.onDone(msg.data); channels.delete(msg.channel); }
    else if (msg.type === "error") { h.onError && h.onError(msg); channels.delete(msg.channel); }
  },
};

function backend() {
  return (window.pywebview && window.pywebview.api) || MOCK;
}

// Start an async task; register handlers keyed to the returned task id so a
// newer start on the same channel supersedes this one client-side.
export async function startTask(method, args, handlers) {
  const res = await backend()[method](...args);
  if (!res || res.ok === false) { handlers.onError && handlers.onError(res || { error: "bridge error" }); return; }
  channels.set(res.channel, { taskId: res.task_id, handlers });
  return res;
}

export async function call(method, ...args) {
  const res = await backend()[method](...args);
  return res;
}

export const isNative = () => !!(window.pywebview && window.pywebview.api);

// ---- browser-dev mock (deterministic canned data) --------------------------
// Lets the whole UI run in a plain browser. Pushes to window.__bridge just like
// the real backend so the async path is exercised identically.

function mockPush(channel, taskId, msg) {
  window.__bridge.push({ ...msg, channel, task_id: taskId });
}
let _mockId = 1000;
const MOCK = {
  _analysis(ticker) {
    const syms = ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "AVGO", "META", "TSLA"];
    const rows_ext = syms.map((s, i) => ({
      symbol: s, name: s + " Corp", sector: "Technology", weight: 0.09 - i * 0.006,
      price: 100 + i * 20, target: 120 + i * 22, upside: 0.3 - i * 0.04,
      target_low: 90 + i * 18, target_high: 150 + i * 25, target_stat: "median",
      n_analysts: 40 - i * 3, flags: i === 7 ? ["few-analysts"] : [], dispersion: 0.4 + i * 0.05,
    }));
    return {
      fund: ticker.toUpperCase(), holdings_source: "issuer file (mock)", holdings_as_of: "2026-07-17",
      blended_upside: 0.18, coverage: 0.45, top_n_weight: 0.5, unanalyzed_tail: 0.5,
      effective_n: 6.4, hhi: 0.14, rows_ext, warnings: [], target_stats_used: ["median"],
      data_quality: { line: "Based on top 8 of ~100 holdings (50% of fund weight) · as of 2026-07-17 (issuer).", all_ok: false,
        facts: [{ key: "basis", label: "Holdings basis", value: "top 8 of ~100 holdings (50% of fund weight)", ok: false }] },
      modes: {
        analyst: { key: "analyst", directional: true, blended: 0.18, caveat: "" },
        valuation: { key: "valuation", directional: true, blended: 0.11, caveat: "Valuation-implied upside from forward P/E reversion (mock)." },
        implied_move: { key: "implied_move", directional: false, blended: 0.09, caveat: "Options-implied 1σ move by next monthly expiry (mock)." },
      },
      rows: rows_ext.map(r => [r.symbol, r.weight, r.price, r.target, r.upside]),
    };
  },
  async start_analyze(ticker) {
    const id = ++_mockId;
    setTimeout(() => { mockPush("analyze", id, { type: "progress", i: 1, n: 2, label: ticker }); }, 60);
    setTimeout(() => { mockPush("analyze", id, { type: "done", data: this._analysis(ticker) }); }, 220);
    return { ok: true, task_id: id, channel: "analyze" };
  },
  async stock_report(ticker) {
    const id = ++_mockId; const sym = (ticker || "").toUpperCase();
    const fund = ["SPY", "QQQ", "VTI", "VOO", "IWM"].includes(sym);
    setTimeout(() => mockPush("stock_report", id, { type: "progress", i: 1, n: 8, label: `Fetching ${sym}` }), 60);
    setTimeout(() => mockPush("stock_report", id, { type: "done", data: fund
      ? { redirect: true, to: "fund", ticker: sym, reason: `${sym} is a fund/ETF; showing the fund report instead.` }
      : { kind: "stock", symbol: sym, degraded: false,
          html: `<!DOCTYPE html><html><body style="font:14px system-ui;padding:24px">`
            + `<h1>${sym} — stock report (mock)</h1><p>Transparent evaluation, checklist, peers, `
            + `fundamentals, technicals, glossary. Descriptive only — not advice or a rating.</p></body></html>` } }), 260);
    return { ok: true, task_id: id, channel: "stock_report" };
  },
  async start_stock_export(sym, fmt, path) {
    const id = ++_mockId;
    setTimeout(() => mockPush("export", id, { type: "done", data: { symbol: sym, html_path: path } }), 120);
    return { ok: true, task_id: id, channel: "export" };
  },
  async start_turnover(fund) {
    const id = ++_mockId;
    const latest = {
      interval_label: "2026-01-01 → 2026-03-02 (60 days)",
      depth_note: "depth: full holdings → full holdings", annualized: true,
      active_turnover: 0.30, active_turnover_annualized: 1.825, passive_drift: 0.03,
      stability: 0.78, entries: [{ symbol: "NVDA", weight: 0.05 }], exits: [{ symbol: "INTC", weight: 0.04 }],
      entry_weight: 0.05, exit_weight: 0.04, unattributable_weight: 0,
      top_increases: [{ symbol: "NVDA", active: 0.05 }, { symbol: "MSFT", active: 0.02 }],
      top_decreases: [{ symbol: "INTC", active: -0.04 }, { symbol: "AAPL", active: -0.03 }],
    };
    const block = {
      tier: "snapshot-derived", reported_ratio: 0.28, reported_read: "28% — approximately the equivalent of replacing about 28% of the portfolio per year",
      reported_as_of: "2025-12-31", latest, intervals: [latest], insufficient_state: null,
      conclusion: "Between 2026-01-01 and 2026-03-02, approximately 183% of the portfolio's weight changed beyond price movement (annualized), with 1 new position and 1 exit.",
      methodology: "Active turnover is ½·Σ|active changeᵢ| … isolates manager trading from price movement.",
    };
    setTimeout(() => mockPush("turnover", id, { type: "progress", i: 2, n: 3, label: "Reading snapshots" }), 60);
    setTimeout(() => mockPush("turnover", id, { type: "done", data: { fund: fund.toUpperCase(), turnover: block } }), 240);
    return { ok: true, task_id: id, channel: "turnover" };
  },
  async start_compare(a, b) {
    const id = ++_mockId;
    setTimeout(() => mockPush("compare", id, { type: "done", data: {
      fund_a: a.toUpperCase(), fund_b: b.toUpperCase(), weighted_overlap: 0.42, n_shared: 6,
      shared: [["NVDA", 0.08, 0.06, 0.06], ["AAPL", 0.07, 0.05, 0.05], ["MSFT", 0.05, 0.04, 0.04]],
      depth_caveat: null, warnings: [], methodology_note: "mock", source_a: "mock", source_b: "mock",
    } }), 180);
    return { ok: true, task_id: id, channel: "compare" };
  },
  async start_signals(ticker) {
    const id = ++_mockId;
    const a = this._analysis(ticker);
    const scores = {}; a.rows_ext.forEach((r, i) => scores[r.symbol] = {
      symbol: r.symbol, composite: 0.5 - i * 0.1, percentile: 90 - i * 10,
      weights_used: { analyst: 0.5, insider: 0.5 },
      components: [{ key: "analyst", score: 0.6, available: true }, { key: "insider", score: 0.4 - i * 0.1, available: true }],
    });
    setTimeout(() => mockPush("signals", id, { type: "done", data: {
      available: true, fund: ticker.toUpperCase(), source: "Mock signals", metered: false,
      weights: { analyst: 1, insider: 1, institutional: 1, fundamentals: 1, momentum: 1 },
      rollup: { avg_percentile: 55, n_scored: 8, insider_buying_count: 5, institutional_rising_count: 6, bullish_consensus_count: 7 },
      scores,
    } }), 200);
    return { ok: true, task_id: id, channel: "signals" };
  },
  async start_screen(funds) {
    const id = ++_mockId;
    setTimeout(() => mockPush("screen", id, { type: "done", data: {
      available: true, funds: funds.map(f => f.toUpperCase()), universe_size: 40, matched: 3, actual_calls: 0, warnings: [],
      rows: [
        { symbol: "NVDA", funds: funds, aggregate_weight: 0.14, upside: 0.45, percentile: 99, insider: 0.9, institutional: 1, sector: "Technology" },
        { symbol: "AAPL", funds: funds, aggregate_weight: 0.13, upside: 0.05, percentile: 60, insider: 0.1, institutional: 1, sector: "Technology" },
      ],
    } }), 200);
    return { ok: true, task_id: id, channel: "screen" };
  },
  async start_benchmark_debug(ticker) {
    const id = ++_mockId;
    setTimeout(() => mockPush("benchmark", id, { type: "done", data: {
      fund: ticker.toUpperCase(), fund_name: ticker.toUpperCase() + " (mock)", category: "Small Growth",
      family: "russell", validation_margin: 0.03, validation_min_obs: 52,
      resolution: {
        primary: "IWO", primary_name: "Russell 2000 Growth", stated: "IWM", stated_name: "Russell 2000",
        secondary: "VTI", secondary_name: "CRSP US Total Market",
        region: "us", tier: "small", style: "growth",
        region_source: "registry (declared)", tier_source: "registry (declared)", style_source: "registry (declared)",
        flags: [], disclosures: [], validated: true,
        candidates: [
          { symbol: "IWO", index_name: "Russell 2000 Growth", r_squared: 0.86, tracking_error: 0.081, observations: 157, plausible: true },
          { symbol: "IWM", index_name: "Russell 2000", r_squared: 0.79, tracking_error: 0.098, observations: 157, plausible: true },
          { symbol: "VTI", index_name: "CRSP US Total Market", r_squared: 0.73, tracking_error: 0.116, observations: 157, plausible: false },
        ],
      },
    } }), 250);
    return { ok: true, task_id: id, channel: "benchmark" };
  },
  async start_portfolio(csvText) {
    const id = ++_mockId;
    const fp = []; for (let i = 0; i < 20; i++) { const s = 0.10 + i * 0.006; fp.push({ std: s, mean: 0.001 + i * 0.0006 }); }
    setTimeout(() => mockPush("portfolio", id, { type: "done", data: {
      ok: true,
      provenance: { window: "3y", frequency: "weekly", observations: 156, window_start: "2021-01-01", window_end: "2024-01-01",
        market_proxy: "VTI", rf_annual: 0.04, shrinkage_intensity: 0.32, condition_number: 14, shrinkage_target: "constant_correlation" },
      assets: [
        { ticker: "AAPL", weight: 0.44, mean_annual: 0.44, se_annual: 0.17, sigma_annual: 0.30, beta: 1.15, sharpe: 1.3 },
        { ticker: "MSFT", weight: 0.09, mean_annual: 0.20, se_annual: 0.15, sigma_annual: 0.26, beta: 1.05, sharpe: 0.7 },
        { ticker: "XOM", weight: 0.23, mean_annual: 0.22, se_annual: 0.19, sigma_annual: 0.32, beta: 0.6, sharpe: 0.6 },
        { ticker: "QQQ", weight: 0.24, mean_annual: 0.18, se_annual: 0.12, sigma_annual: 0.21, beta: 1.1, sharpe: 0.9 },
      ],
      portfolio: { mean_annual: 0.28, std_annual: 0.20, sharpe: 1.2, beta: 1.0, hhi: 0.31, effective_n: 3.2 },
      correlation: { tickers: ["AAPL", "MSFT", "XOM", "QQQ"], matrix: [[1, .6, .3, .7], [.6, 1, .3, .7], [.3, .3, 1, .4], [.7, .7, .4, 1]] },
      frontier: { points: fp, warnings: [] },
      named_portfolios: {
        current: { weights: { AAPL: .44, QQQ: .24, XOM: .23, MSFT: .09 }, mean: 0.0054, std: 0.028, sharpe: 1.2 },
        mvp: { weights: { QQQ: .39, MSFT: .25, AAPL: .19, XOM: .17 }, mean: 0.004, std: 0.024, sharpe: 1.0 },
        tangency: { weights: { QQQ: .57, AAPL: .28, XOM: .11, MSFT: .04 }, mean: 0.006, std: 0.03, sharpe: 1.4, note: "The tangency portfolio is highly sensitive to the estimated mean returns — small changes flip it entirely." },
        equal_weight: { weights: { AAPL: .25, MSFT: .25, XOM: .25, QQQ: .25 }, mean: 0.005, std: 0.026, sharpe: 1.1 },
      },
      cml: [{ std: 0, mean: 0.00075 }, { std: 0.04, mean: 0.008 }],
      efficiency_gap: { dominated: true, line: "Portfolios existed in the historical sample with the same volatility and 1.2 pp higher mean return." },
      look_through: { line_item_effective_n: 3.2, look_through_effective_n: 2.7, diversification_gap: -0.5, unmapped_weight: 0,
        exposures: [{ symbol: "AAPL", total_weight: 0.54, sources: [{ source: "direct", weight: 0.44 }, { source: "QQQ", weight: 0.10 }] },
          { symbol: "MSFT", total_weight: 0.17, sources: [{ source: "MSFT", weight: 0.09 }, { source: "QQQ", weight: 0.08 }] }], sector_allocation: {}, pairwise_overlap: [], coverage: {}, warnings: [] },
      resampled_cloud: { enabled: true, B: 40, frontiers: [fp.map(p => ({ std: p.std * 1.05, mean: p.mean })), fp.map(p => ({ std: p.std * 0.95, mean: p.mean }))] },
      whatif_inputs: { tickers: ["AAPL", "MSFT", "XOM", "QQQ"], m: [0.0085, 0.0038, 0.0042, 0.0035],
        C: [[.0009, .0004, .0002, .0005], [.0004, .0007, .0002, .0004], [.0002, .0002, .001, .0003], [.0005, .0004, .0003, .0005]],
        rf_period: 0.00075, betas: [1.15, 1.05, 0.6, 1.1], periods_per_year: 52 },
      narrative: ["In the historical sample the portfolio's mean return was 28% annualized with volatility 20%."],
      disclosures: [], compliance: {
        whatif: "Hypothetical allocation computed from historical sample statistics — not a recommendation.",
        portfolio: "Frontier and named portfolios are artifacts of historical sample statistics with substantial estimation error; they are not predictions or advice.",
        change_list_title: "Changes required to reach this hypothetical allocation", tangency_caveat: "The tangency portfolio is highly sensitive to the estimated mean returns." },
    } }), 300);
    return { ok: true, task_id: id, channel: "portfolio" };
  },
  async start_holding_detail(fund, symbol) {
    const id = ++_mockId;
    const dates = []; const sym = []; const fnd = []; const bmk = [];
    for (let i = 0; i < 52; i++) { dates.push(`2024-${String((i % 12) + 1).padStart(2, "0")}-01`);
      sym.push(100 * (1 + i * 0.012)); fnd.push(100 * (1 + i * 0.006)); bmk.push(100 * (1 + i * 0.004)); }
    setTimeout(() => mockPush("holding", id, { type: "done", data: {
      symbol: symbol.toUpperCase(), name: symbol.toUpperCase() + " Corp", sector: "Technology",
      weight_in_fund: 0.076, price: 200, as_of: "2024-01-01", fund_symbol: fund.toUpperCase(),
      benchmark_symbol: "VTI", window: "1Y", analyzable: true,
      target: 290, upside: 0.45, target_low: 240, target_high: 340, target_stat: "median",
      n_analysts: 42, dispersion: 0.34, flags: ["wide-dispersion"],
      forward_pe: 32.5, trailing_pe: 55, market_cap: 3.2e12, fundamentals: null,
      fundamentals_note: "Fundamentals require a configured data provider (e.g. FMP); showing quote-level metrics only.",
      beta_to_fund: 1.35, r2_to_fund: 0.78, beta_to_benchmark: 1.6, r2_to_benchmark: 0.62, volatility_annual: 0.42,
      rebased: { dates, order: [symbol.toUpperCase(), fund.toUpperCase(), "VTI"],
        [symbol.toUpperCase()]: sym, [fund.toUpperCase()]: fnd, VTI: bmk },
      contribution: 0.062, window_return: 0.82, also_held_in: ["SPY", "VUG"], combined_exposure: 0.11,
      caveats: ["Analyst price targets are third-party opinion (~12-month horizon), a screening signal only — not a valuation and not investment guidance.",
        "Beta describes how this holding has moved relative to the fund/market in the past, not a forecast; a low R² means the reference explains little of its movement.",
        "Historical contribution and price history are past performance and do not indicate future results."],
    } }), 220);
    return { ok: true, task_id: id, channel: "holding" };
  },
  async start_visual_analytics(fund, opts) {
    const id = ++_mockId; const ya = (opts && opts.y_axis) || "return";
    const syms = ["NVDA", "AAPL", "MSFT", "XOM", "QQQ"];
    const points = syms.map((s, i) => ({ symbol: s, name: s, sector: i === 3 ? "Energy" : "Tech",
      weight: 0.3 - i * 0.04, volatility: 0.25 + i * 0.03,
      y_value: ya === "upside" ? 0.3 - i * 0.05 : 0.4 - i * 0.08, correlation: 0.8 - i * 0.25 }));
    setTimeout(() => mockPush("visual", id, { type: "done", data: {
      fund: fund.toUpperCase(), window: "1Y", y_axis: ya, risk_axis: "vol",
      bubble_map: { points, tail_weight: 0.06, tail_count: 12, window: "1Y", frequency: "weekly", y_axis: ya,
        analyzed_weight: 0.9, excluded: [], fund_point: { symbol: "FUND", volatility: 0.20, y_value: 0.18 },
        benchmark_point: { symbol: "VTI", volatility: 0.16, y_value: 0.12 },
        subtitle: `holdings by realized volatility and ${ya === "upside" ? "analyst upside" : "return"}, 1Y · weekly · 90% of fund weight`,
        caveat: "Realized volatility and total return over the window shown — past performance, not a forecast.", caveats: [] },
      quality_matrix: { available: true, reason: null, risk_axis: "vol", y_source: "composite",
        risk_median: 0.28, composite_median: 62,
        points: syms.map((s, i) => ({ symbol: s, name: s, weight: 0.3 - i * 0.04, risk: 0.25 + i * 0.03, composite_percentile: 88 - i * 14, y_source: "composite" })),
        quadrant_labels: { tl: "higher composite · lower volatility", tr: "higher composite · higher volatility", bl: "lower composite · lower volatility", br: "lower composite · higher volatility" },
        caveat: "The composite is a relative, lagged screen; volatility/beta are historical. Coordinates, not verdicts.", caveats: [] },
      active: {
        fund: fund.toUpperCase(), benchmark_symbol: "IWM", benchmark_name: "Russell 2000",
        active_share: 0.34, active_share_read: "moderately different from the benchmark", suppressed: false,
        overweights: [{ symbol: "NVDA", w_fund: 0.09, w_benchmark: 0.01, active_weight: 0.08 }, { symbol: "AAPL", w_fund: 0.08, w_benchmark: 0.02, active_weight: 0.06 }],
        underweights: [{ symbol: "XOM", w_fund: 0.0, w_benchmark: 0.05, active_weight: -0.05 }],
        fund_as_of: "2024-01-01", benchmark_as_of: "2023-12-29", fund_expense: 0.0095, benchmark_expense: 0.0019,
        fee_drag: { years: 10, cumulative_cost: 720, illustration_note: "Illustration only: on $10,000 over 10 years, assuming both funds earn the same gross return, the expense-ratio difference alone compounds to about $720. Not a prediction of returns." },
        summary_line: "expense ratio 0.95% vs 0.19% for IWM; active share 34%", caveats: [] },
    } }), 260);
    return { ok: true, task_id: id, channel: "visual" };
  },
  async start_attribution(fund, opts) {
    const id = ++_mockId; const w = (opts && opts.window) || "1Y";
    const mk = (s, wt, r, up) => ({ symbol: s, name: s, weight: wt, window_return: r, contribution: wt * r, upside: up });
    setTimeout(() => mockPush("attribution", id, { type: "done", data: {
      fund: fund.toUpperCase(), window: w, as_of: "2024-01-01", analyzed_coverage: 0.5,
      fund_window_return: 0.22,
      contributor_label: `top contributors (past ${w})`, detractor_label: `top detractors (past ${w})`,
      top_contributors: [mk("NVDA", 0.08, 0.82, -0.05), mk("MSFT", 0.08, 0.30, 0.12)],
      top_detractors: [mk("INTC", 0.03, -0.25, 0.20), mk("PYPL", 0.02, -0.18, 0.15)],
      residual: 0.02, excluded: [],
      caveat: "First-order approximation: current weights applied to window returns (holdings-weight history is not available). Retrospective and past-performance only — contribution over a past window does not indicate future results or the quality of a holding.",
    } }), 200);
    return { ok: true, task_id: id, channel: "attribution" };
  },
  async history_funds() { return { ok: true, data: ["QQQ", "SPY"] }; },
  async history_runs() { return { ok: true, data: [
    { ts_utc: "2026-06-01T10:00:00", blended_upside: 0.1, coverage: 0.4, depth_desc: "top 10" },
    { ts_utc: "2026-07-01T10:00:00", blended_upside: 0.15, coverage: 0.45, depth_desc: "top 10" }] }; },
  async list_screens() { return { ok: true, data: [] }; },
  async get_config() { return { ok: true, data: { theme: "dark", default_window: [1180, 760], fmp_configured: false } }; },
  async glossary() {
    return { ok: true, data: {
      upside: { term: "Target upside", definition: "The % difference between the analysts' consensus target and the price. Third-party consensus, not our estimate." },
      target: { term: "Price target (consensus)", definition: "The analysts' consensus price target, a third-party ~12-month figure." },
      dispersion: { term: "Target dispersion", definition: "How spread out analyst targets are: (high − low) ÷ target. Wider = less agreement." },
      analyst_coverage: { term: "Analyst coverage", definition: "The number of analysts contributing targets or ratings." },
      effective_n: { term: "Effective number of holdings", definition: "How many equal-weight positions give the same concentration; well below the raw count means a few names dominate." },
    } };
  },
  async set_config(p) { return { ok: true, data: { ui: p } }; },
  async save_dialog() { return { ok: true, data: "/tmp/mock_report.html" }; },
  async start_export() { const id = ++_mockId;
    setTimeout(() => mockPush("export", id, { type: "done", data: { available: true, fund: "MOCK", html_path: "/tmp/mock.html" } }), 300);
    return { ok: true, task_id: id, channel: "export" }; },
  async open_path() { return { ok: true, data: {} }; },
};
