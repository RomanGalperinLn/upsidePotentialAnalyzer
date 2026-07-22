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
  const c = registry.get("hd-chart");
  if (c) { c.destroy(); registry.delete("hd-chart"); }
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

// Signals composite bars (percentile).
export function signalsChart(canvasId, scores) {
  const t = theme();
  const rows = Object.values(scores).filter(s => s.percentile != null)
    .sort((a, b) => b.percentile - a.percentile).slice(0, 15).reverse();
  render(canvasId, {
    type: "bar",
    data: { labels: rows.map(r => r.symbol), datasets: [{ data: rows.map(r => r.percentile),
      backgroundColor: t.accent, barPercentage: 0.7 }] },
    options: { ...base(t), indexAxis: "y", plugins: { ...base(t).plugins, legend: { display: false } },
      scales: { ...base(t).scales, x: { ...base(t).scales.x, min: 0, max: 100 } } },
  });
}
