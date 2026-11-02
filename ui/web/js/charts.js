// Chart.js wrappers — the LIVE, interactive charts (§6.1). Fed JSON from the
// Python engine across the bridge; responsive and theme-aware. This is a
// genuine upgrade over the static matplotlib PNGs — but it is entirely
// separate from the EXPORT charts, which stay matplotlib base64 in the report
// (§6.2). Nothing here touches the exported file.
//
// Chart.js is bundled locally (vendor/chart.umd.min.js) — no CDN, works offline.

const registry = new Map(); // canvas id -> Chart instance (reused, not leaked)

function theme() {
  const s = getComputedStyle(document.documentElement);
  return {
    ink: s.getPropertyValue("--ink").trim(),
    dim: s.getPropertyValue("--ink-dim").trim(),
    grid: s.getPropertyValue("--chart-grid").trim(),
    accent: s.getPropertyValue("--accent").trim(),
    pos: s.getPropertyValue("--pos").trim(),
    neg: s.getPropertyValue("--neg").trim(),
  };
}

function base(t) {
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    plugins: { legend: { labels: { color: t.dim, boxWidth: 12, font: { size: 11 } } } },
    scales: {
      x: { ticks: { color: t.dim, font: { size: 10 } }, grid: { color: t.grid } },
      y: { ticks: { color: t.dim, font: { size: 10 } }, grid: { color: t.grid } },
    },
  };
}

function render(canvasId, config) {
  const el = document.getElementById(canvasId);
  if (!el) return;
  if (registry.has(canvasId)) registry.get(canvasId).destroy();
  registry.set(canvasId, new window.Chart(el, config));
}

export function destroyAll() {
  for (const c of registry.values()) c.destroy();
  registry.clear();
}

// Destroy just the holding-detail chart (modal close).
export function destroyDetail() {
  destroy("hd-chart");
}

// Destroy one chart by canvas id.
export function destroy(canvasId) {
  const c = registry.get(canvasId);
  if (c) { c.destroy(); registry.delete(canvasId); }
}

// diverging correlation colour (−1 blue … 0 grey … +1 red)
function corrColor(c) {
  if (c == null) return "rgba(140,150,160,0.6)";
  const t = Math.max(-1, Math.min(1, c));
  return t >= 0 ? `rgba(${180 + t * 40}, ${100 - t * 60}, ${100 - t * 60}, 0.75)`
                : `rgba(${90 + t * 40}, ${120}, ${200 + t * 40}, 0.75)`;
}

// Risk/return/correlation bubble map (§1). onPick(symbol) opens the holding.
export function bubbleChart(canvasId, bubble, onPick) {
  const t = theme();
  const pts = (bubble.points || []).filter(p => p.volatility != null && p.y_value != null);
  const data = pts.map(p => ({ x: p.volatility * 100, y: p.y_value * 100,
    r: Math.max(5, Math.sqrt((p.weight || 0)) * 55), symbol: p.symbol, corr: p.correlation }));
  const refs = [];
  if (bubble.fund_point && bubble.fund_point.volatility != null && bubble.y_axis === "return")
    refs.push({ x: bubble.fund_point.volatility * 100, y: bubble.fund_point.y_value * 100, r: 8, symbol: "FUND", corr: null });
  if (bubble.benchmark_point && bubble.benchmark_point.volatility != null)
    refs.push({ x: bubble.benchmark_point.volatility * 100, y: bubble.benchmark_point.y_value * 100, r: 8, symbol: bubble.benchmark_point.symbol, corr: null });
  render(canvasId, {
    type: "bubble",
    data: { datasets: [
      { label: "holdings", data, backgroundColor: data.map(d => corrColor(d.corr)), borderColor: "rgba(255,255,255,0.5)" },
      { label: "fund / benchmark", data: refs, backgroundColor: t.ink, borderColor: "white" }] },
    options: { ...base(t), onClick: (e, els) => {
        if (els.length && onPick) { const d = data[els[0].index] || refs[els[0].index]; if (d && d.symbol && d.symbol !== "FUND") onPick(d.symbol); } },
      plugins: { ...base(t).plugins, legend: { display: false },
        tooltip: { callbacks: { label: c => { const d = c.raw; return `${d.symbol}: vol ${d.x.toFixed(1)}%, ${bubble.y_axis === "return" ? "ret" : "upside"} ${d.y.toFixed(1)}%` + (d.corr != null ? `, corr ${d.corr.toFixed(2)}` : ""); } } } },
      scales: { x: { title: { display: true, text: "Annualized volatility %", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } },
        y: { title: { display: true, text: bubble.y_axis === "return" ? "Return %" : "Analyst upside %", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } } } },
  });
}

// Quality/risk matrix (§2): x=risk, y=composite percentile, quadrant medians.
export function matrixChart(canvasId, matrix, onPick) {
  const t = theme();
  if (!matrix.available) { destroyDetail(); return; }
  const isVol = matrix.risk_axis === "vol";
  const pts = (matrix.points || []).filter(p => p.risk != null && p.composite_percentile != null);
  const data = pts.map(p => ({ x: p.risk * (isVol ? 100 : 1), y: p.composite_percentile,
    r: Math.max(5, Math.sqrt((p.weight || 0)) * 55), symbol: p.symbol }));
  const rm = matrix.risk_median != null ? matrix.risk_median * (isVol ? 100 : 1) : null;
  const cm = matrix.composite_median;
  render(canvasId, {
    type: "bubble",
    data: { datasets: [{ label: "holdings", data, backgroundColor: "rgba(42,157,141,0.7)", borderColor: "white" }] },
    options: { ...base(t), onClick: (e, els) => { if (els.length && onPick) { const d = data[els[0].index]; if (d) onPick(d.symbol); } },
      plugins: { ...base(t).plugins, legend: { display: false },
        tooltip: { callbacks: { label: c => `${c.raw.symbol}: ${isVol ? "vol" : "beta"} ${c.raw.x.toFixed(isVol ? 1 : 2)}, composite ${c.raw.y.toFixed(0)}` } } },
      scales: { x: { title: { display: true, text: isVol ? "Volatility %" : "Beta", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } },
        y: { min: 0, max: 100, title: { display: true, text: "Composite percentile", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } } } },
    plugins: [{ id: "quadrants", afterDraw(chart) {
      const { ctx, scales: { x, y } } = chart; ctx.save(); ctx.strokeStyle = t.dim; ctx.setLineDash([4, 4]); ctx.lineWidth = 1;
      if (rm != null) { ctx.beginPath(); ctx.moveTo(x.getPixelForValue(rm), y.top); ctx.lineTo(x.getPixelForValue(rm), y.bottom); ctx.stroke(); }
      if (cm != null) { ctx.beginPath(); ctx.moveTo(x.left, y.getPixelForValue(cm)); ctx.lineTo(x.right, y.getPixelForValue(cm)); ctx.stroke(); }
      ctx.restore(); } }],
  });
}

// Rebased price history for the holding vs its fund and benchmark (§3.3).
export function detailChart(canvasId, rebased) {
  const t = theme();
  const colors = [t.accent, t.pos, t.dim];
  const datasets = (rebased.order || []).map((key, i) => ({
    label: key, data: rebased[key], borderColor: colors[i % colors.length],
    backgroundColor: "transparent", borderWidth: i === 0 ? 2 : 1.3,
    pointRadius: 0, tension: 0.1,
  }));
  render(canvasId, {
    type: "line",
    data: { labels: rebased.dates, datasets },
    options: { ...base(t), plugins: { ...base(t).plugins,
      legend: { labels: { color: t.dim, boxWidth: 10, font: { size: 10 } } } },
      scales: { ...base(t).scales, x: { ...base(t).scales.x, ticks: { color: t.dim, maxTicksLimit: 6, font: { size: 9 } } } } },
  });
}

// Redraw everything on theme change (colours are read at build time).
export function retheme(redraw) {
  destroyAll();
  redraw && redraw();
}

// Horizontal upside bars with low/high dispersion whiskers.
export function upsideChart(canvasId, rows) {
  const t = theme();
  const kept = rows.filter(r => r.upside != null).slice(0, 20).reverse();
  const labels = kept.map(r => r.symbol);
  const data = kept.map(r => r.upside * 100);
  const colors = data.map(v => v >= 0 ? t.pos : t.neg);
  // whiskers drawn via a custom afterDraw plugin
  const whiskers = kept.map(r => (r.target_low != null && r.target_high != null && r.price)
    ? [(r.target_low / r.price - 1) * 100, (r.target_high / r.price - 1) * 100] : null);
  const cfg = {
    type: "bar",
    data: { labels, datasets: [{ data, backgroundColor: colors, borderWidth: 0, barPercentage: 0.7 }] },
    options: { ...base(t), indexAxis: "y", plugins: { ...base(t).plugins, legend: { display: false },
      tooltip: { callbacks: { label: c => `${labels[c.dataIndex]}: ${c.raw.toFixed(1)}%` } } } },
    plugins: [{
      id: "whiskers",
      afterDatasetsDraw(chart) {
        const { ctx, scales: { x, y }, chartArea } = chart;
        const clamp = px => Math.max(chartArea.left, Math.min(chartArea.right, px));
        ctx.save(); ctx.strokeStyle = t.dim; ctx.lineWidth = 1;
        whiskers.forEach((w, i) => { if (!w) return;
          // clamp to the plot area so a low/high beyond the axis never draws
          // over the y-axis labels (dispersion can run negative)
          const yc = y.getPixelForValue(i), lo = clamp(x.getPixelForValue(w[0])), hi = clamp(x.getPixelForValue(w[1]));
          ctx.beginPath(); ctx.moveTo(lo, yc); ctx.lineTo(hi, yc);
          ctx.moveTo(lo, yc - 4); ctx.lineTo(lo, yc + 4); ctx.moveTo(hi, yc - 4); ctx.lineTo(hi, yc + 4); ctx.stroke();
        });
        ctx.restore();
      },
    }],
  };
  render(canvasId, cfg);
}

// Paired bars for two funds' shared-holding weights.
export function overlapChart(canvasId, shared, fundA, fundB) {
  const t = theme();
  const top = shared.slice(0, 15).reverse();
  render(canvasId, {
    type: "bar",
    data: { labels: top.map(r => r[0]), datasets: [
      { label: fundA, data: top.map(r => r[1] * 100), backgroundColor: t.accent },
      { label: fundB, data: top.map(r => r[2] * 100), backgroundColor: t.pos }] },
    options: { ...base(t), indexAxis: "y" },
  });
}

// Turnover over time (§5): annualized active turnover vs passive drift per
// interval — manager action beside market movement.
export function turnoverChart(canvasId, intervals) {
  const t = theme();
  const labels = intervals.map(it => it.interval_label || "");
  const active = intervals.map(it =>
    ((it.annualized ? it.active_turnover_annualized : it.active_turnover) || 0) * 100);
  const passive = intervals.map(it => (it.passive_drift || 0) * 100);
  render(canvasId, {
    type: "bar",
    data: { labels, datasets: [
      { label: "active turnover (annualized)", data: active, backgroundColor: t.accent },
      { label: "passive drift (market)", data: passive, backgroundColor: t.dim }] },
    options: { ...base(t), scales: { ...base(t).scales,
      y: { ...base(t).scales.y, title: { display: true, text: "% of portfolio weight", color: t.dim } } } },
  });
}

// History time series of blended upside.
export function historyChart(canvasId, runs) {
  const t = theme();
  const pts = runs.filter(r => r.blended_upside != null);
  render(canvasId, {
    type: "line",
    data: { labels: pts.map(r => (r.ts_utc || "").slice(0, 10)),
      datasets: [{ data: pts.map(r => r.blended_upside * 100), borderColor: t.accent,
        backgroundColor: "transparent", tension: 0.15, pointRadius: 3, pointBackgroundColor: t.accent }] },
    options: { ...base(t), plugins: { ...base(t).plugins, legend: { display: false } } },
  });
}

// Comparability-segmented history (§A3/A4): one time-axis line PER basis segment,
// so a depth/provider change renders as a BREAK (a new line), never a connecting
// cliff. Basis changes get a dashed vertical annotation. A ≥5-point segment is
// downsampled visually (nth-point) so a dense cluster doesn't smear the line.
export function historySegmentedChart(canvasId, seg) {
  const t = theme();
  const segColors = [t.accent, t.pos, t.warn || "#e0a13c", t.neg, t.dim];
  const toXY = pts => pts.filter(r => r.blended_upside != null)
    .map(r => ({ x: (r.ts_utc || "").replace("T", " ").slice(0, 16), y: r.blended_upside * 100 }));
  const downsample = xy => {
    if (xy.length <= 12) return xy;                 // keep small series intact
    const step = Math.ceil(xy.length / 12);
    const out = xy.filter((_, i) => i % step === 0);
    if (out[out.length - 1] !== xy[xy.length - 1]) out.push(xy[xy.length - 1]);  // always keep the last
    return out;
  };
  const datasets = (seg.segments || []).map((s, i) => {
    const xy = downsample(toXY(s.points));
    const color = segColors[i % segColors.length];
    return {
      label: s.basis_label, data: xy, borderColor: color, backgroundColor: "transparent",
      tension: 0.1, pointRadius: 3, pointBackgroundColor: color,
      showLine: s.connectable !== false && xy.length >= 2,   // 1-point segment = lone marker
      spanGaps: false,                                        // gaps render as gaps (§A4)
    };
  });
  // y-limits from data with sane padding.
  const ys = datasets.flatMap(d => d.data.map(p => p.y));
  const pad = ys.length ? Math.max(2, (Math.max(...ys) - Math.min(...ys)) * 0.12) : 5;
  render(canvasId, {
    type: "line",
    data: { datasets },
    options: { ...base(t),
      plugins: { ...base(t).plugins,
        legend: { display: datasets.length > 1, labels: { color: t.dim, boxWidth: 10, font: { size: 10 } } },
        tooltip: { callbacks: { title: items => items[0].raw.x } } },
      scales: {
        x: { type: "category", ticks: { color: t.dim, maxRotation: 40, autoSkip: true, maxTicksLimit: 8 },
             grid: { color: t.grid } },
        y: { title: { display: true, text: "Blended upside % (same-basis only)", color: t.dim },
             suggestedMin: ys.length ? Math.min(...ys) - pad : undefined,
             suggestedMax: ys.length ? Math.max(...ys) + pad : undefined,
             ticks: { color: t.dim }, grid: { color: t.grid } } } },
  });
}

// Efficient frontier scatter: the frontier line, resampled cloud, CML, and the
// named-portfolio points — all annualized. `result` is the portfolio result dict.
export function frontierChart(canvasId, result) {
  const t = theme();
  const ppy = (result.whatif_inputs || {}).periods_per_year || 52;
  const sq = Math.sqrt(ppy);
  const ann = pts => pts.map(p => ({ x: p.std * sq * 100, y: p.mean * ppy * 100 }));
  const datasets = [];
  const cloud = result.resampled_cloud;
  if (cloud && cloud.enabled) {
    cloud.frontiers.slice(0, 40).forEach((f, i) => datasets.push({
      type: "line", data: ann(f), borderColor: "rgba(158,197,255,0.12)", borderWidth: 1,
      pointRadius: 0, showLine: true, order: 1, label: i === 0 ? "resampled" : undefined,
    }));
  }
  datasets.push({ type: "line", label: "Efficient frontier", data: ann(result.frontier.points),
    borderColor: t.accent, borderWidth: 2, pointRadius: 0, showLine: true, order: 2 });
  if (result.cml && result.cml.length) datasets.push({ type: "line", label: "CML",
    data: ann(result.cml), borderColor: t.pos, borderDash: [5, 4], borderWidth: 1.4, pointRadius: 0, showLine: true, order: 2 });
  const named = result.named_portfolios || {};
  const marks = [["mvp", t.accent, "Min-variance"], ["tangency", t.warn || "#e0a13c", "Tangency"],
    ["current", t.neg, "Current"], ["equal_weight", t.dim, "Equal weight"]];
  marks.forEach(([k, color, label]) => { const p = named[k];
    if (p) datasets.push({ type: "scatter", label, data: [{ x: p.std * sq * 100, y: p.mean * ppy * 100 }],
      backgroundColor: color, pointRadius: 6, order: 0 }); });
  render(canvasId, { data: { datasets }, options: { ...base(t),
    plugins: { ...base(t).plugins, legend: { labels: { color: t.dim, boxWidth: 10, font: { size: 10 },
      filter: it => it.text && it.text !== "resampled" && it.text !== undefined } } },
    scales: { x: { title: { display: true, text: "Volatility σ % (ann.)", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } },
      y: { title: { display: true, text: "Return μ % (ann.)", color: t.dim }, ticks: { color: t.dim }, grid: { color: t.grid } } } } });
}
