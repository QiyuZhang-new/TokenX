/**
 * Offline SVG chart renderer for Valuation vs Remaining Time curve.
 */

export function renderValuationCurveSvg({
  curve = [],
  askPriceFen = 0,
  effectiveMinutes = 0,
  currentMaxBidFen = 0,
}) {
  if (!curve.length) {
    return `<div class="empty-state">暂无曲线数据</div>`;
  }

  const width = 460;
  const height = 195;
  const padL = 44;
  const padR = 16;
  const padT = 16;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const maxMin = Math.max(60, ...curve.map((p) => p.minutes));
  const askCny = askPriceFen / 100;
  const maxYRaw = Math.max(
    askCny * 1.15,
    ...curve.map((p) => p.max_bid_fen / 100),
    ...curve.map((p) => p.conservative_max_bid_fen / 100),
    5
  );
  const maxY = Math.ceil(maxYRaw / 5) * 5;

  const xOf = (m) => padL + (m / maxMin) * plotW;
  const yOf = (cny) => padT + plotH - (Math.max(0, cny) / maxY) * plotH;

  const expectedPoints = curve.map((p) => `${xOf(p.minutes).toFixed(1)},${yOf(p.max_bid_fen / 100).toFixed(1)}`).join(" ");
  const conservativePoints = curve
    .map((p) => `${xOf(p.minutes).toFixed(1)},${yOf(p.conservative_max_bid_fen / 100).toFixed(1)}`)
    .join(" ");

  const yTicks = 4;
  let gridSvg = "";
  for (let i = 0; i <= yTicks; i++) {
    const val = (maxY * i) / yTicks;
    const y = yOf(val);
    gridSvg += `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${width - padR}" y2="${y.toFixed(1)}" stroke="#1e2b42" stroke-width="1" />
      <text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" fill="#647794" font-size="10" font-family="ui-monospace, monospace">¥${val.toFixed(0)}</text>
    `;
  }

  const maxHours = Math.ceil(maxMin / 60);
  const hourStep = maxHours > 8 ? 2 : 1;
  for (let h = 0; h <= maxHours; h += hourStep) {
    const m = h * 60;
    if (m > maxMin + 1) continue;
    const x = xOf(m);
    gridSvg += `
      <line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${height - padB}" stroke="#192438" stroke-width="1" />
      <text x="${x.toFixed(1)}" y="${height - 10}" text-anchor="middle" fill="#647794" font-size="10" font-family="ui-monospace, monospace">${h}h</text>
    `;
  }

  const askY = yOf(askCny);
  const effX = xOf(Math.min(maxMin, Math.max(0, effectiveMinutes)));
  const effY = yOf(currentMaxBidFen / 100);
  const effLabel = `${(effectiveMinutes / 60).toFixed(1)}h · ¥${(currentMaxBidFen / 100).toFixed(2)}`;
  const labelAnchor = effX > width - 120 ? "end" : "start";
  const labelOffsetX = effX > width - 120 ? -8 : 8;

  return `
    <div class="chart-legend">
      <span class="legend-item"><span class="legend-line" style="background:#38bdf8"></span>预期估值 (max_bid)</span>
      <span class="legend-item"><span class="legend-line" style="background:#f59e0b;border-top:1px dashed #f59e0b"></span>保守估值</span>
      <span class="legend-item"><span class="legend-line" style="background:#f43f5e"></span>卖单整包价 ¥${askCny.toFixed(2)}</span>
    </div>
    <svg viewBox="0 0 ${width} ${height}" width="100%" height="195" role="img" aria-label="估值随剩余时间变化曲线">
      ${gridSvg}
      <!-- Ask price reference line -->
      <line x1="${padL}" y1="${askY.toFixed(1)}" x2="${width - padR}" y2="${askY.toFixed(1)}"
            stroke="#f43f5e" stroke-width="1.2" stroke-dasharray="4 3" />
      <!-- Conservative valuation curve -->
      <polyline fill="none" stroke="#f59e0b" stroke-width="1.6" stroke-dasharray="5 3" points="${conservativePoints}" />
      <!-- Expected valuation curve -->
      <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="${expectedPoints}" />
      <!-- Effective remaining time marker -->
      <line x1="${effX.toFixed(1)}" y1="${padT}" x2="${effX.toFixed(1)}" y2="${height - padB}"
            stroke="#10b981" stroke-width="1.2" stroke-dasharray="2 2" />
      <circle cx="${effX.toFixed(1)}" cy="${effY.toFixed(1)}" r="4.5" fill="#10b981" stroke="#06101c" stroke-width="1.5" />
      <text x="${(effX + labelOffsetX).toFixed(1)}" y="${Math.max(padT + 11, effY - 7).toFixed(1)}"
            text-anchor="${labelAnchor}" fill="#a7f3d0" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">
        ${effLabel}
      </text>
      <text x="${width - padR}" y="${height - 10}" text-anchor="end" fill="#647794" font-size="9.5">剩余可用时间</text>
    </svg>
  `;
}

/**
 * Offline SVG chart: Cumulative realized net utility (welfare) over simulation time vs optional no-trade baseline.
 */
export function renderUtilityTimelineSvg({
  timeline = [],
  baselineTimeline = [],
  markers = [],
  label = "当前策略总福利 W (分)",
}) {
  if (!timeline.length) {
    return `<div class="empty-state">暂无时间序列快照（请先单步、快进或运行完整仿真）</div>`;
  }
  const width = 560;
  const height = 200;
  const padL = 56;
  const padR = 16;
  const padT = 18;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const allPts = [...timeline, ...(baselineTimeline || [])];
  const minT = Math.min(...allPts.map((p) => p.sim_time_s));
  const maxT = Math.max(minT + 60, ...allPts.map((p) => p.sim_time_s));
  const minYRaw = Math.min(0, ...allPts.map((p) => p.welfare_fen));
  const maxYRaw = Math.max(100, ...allPts.map((p) => p.welfare_fen));
  const spanY = Math.max(100, maxYRaw - minYRaw);
  const yMin = minYRaw - spanY * 0.08;
  const yMax = maxYRaw + spanY * 0.08;

  const xOf = (t) => padL + ((t - minT) / (maxT - minT)) * plotW;
  const yOf = (v) => padT + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yOf(val);
    grid += `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${width - padR}" y2="${y.toFixed(1)}" stroke="#1e2b42" stroke-width="1" />
      <text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" fill="#647794" font-size="10" font-family="ui-monospace, monospace">${Math.round(val)}</text>
    `;
  }
  const zeroY = yOf(0);
  const mainLine = timeline.map((p) => `${xOf(p.sim_time_s).toFixed(1)},${yOf(p.welfare_fen).toFixed(1)}`).join(" ");
  const baseLine = (baselineTimeline || [])
    .map((p) => `${xOf(p.sim_time_s).toFixed(1)},${yOf(p.welfare_fen).toFixed(1)}`)
    .join(" ");

  let markerSvg = "";
  (markers || []).forEach((m, idx) => {
    const mt = Number(m.time_s);
    if (!Number.isFinite(mt) || mt < minT || mt > maxT) return;
    const mx = xOf(mt);
    const color = m.color || "#f59e0b";
    const ly = padT + 10 + (idx % 3) * 11;
    markerSvg += `
      <line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${height - padB}" stroke="${color}" stroke-width="1.1" stroke-dasharray="3 2" opacity="0.8" />
      <text x="${(mx + 3).toFixed(1)}" y="${ly}" fill="${color}" font-size="9" font-family="ui-monospace, monospace">${m.label || ""}</text>
    `;
  });

  const firstLbl = (timeline[0].sim_time_display || "").slice(11, 16);
  const lastLbl = (timeline[timeline.length - 1].sim_time_display || "").slice(11, 16);
  return `
    <div class="chart-legend">
      <span class="legend-item"><span class="legend-line" style="background:#38bdf8"></span>${label}</span>
      ${baseLine ? `<span class="legend-item"><span class="legend-line" style="background:#94a3b8;border-top:1px dashed #94a3b8"></span>无交易基线 B0+S0 (分)</span>` : ""}
      ${markers && markers.length ? `<span class="legend-item text-muted">虚线：入场波次 / 冲击触发 / 交易收盘</span>` : ""}
      <span class="legend-item text-muted">单位：整数分（模拟数据）</span>
    </div>
    <svg viewBox="0 0 ${width} ${height}" width="100%" height="200" role="img" aria-label="累计已实现净效用曲线">
      ${grid}
      <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${width - padR}" y2="${zeroY.toFixed(1)}" stroke="#475569" stroke-width="1.1" stroke-dasharray="3 3" />
      ${markerSvg}
      ${baseLine ? `<polyline fill="none" stroke="#94a3b8" stroke-width="1.6" stroke-dasharray="5 3" points="${baseLine}" />` : ""}
      <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="${mainLine}" />
      <text x="${padL}" y="${height - 10}" text-anchor="start" fill="#647794" font-size="10" font-family="ui-monospace, monospace">${firstLbl}</text>
      <text x="${width - padR}" y="${height - 10}" text-anchor="end" fill="#647794" font-size="10" font-family="ui-monospace, monospace">${lastLbl}</text>
    </svg>
  `;
}

/**
 * Offline SVG chart: Per-seed paired difference bar chart with zero baseline & mean/CI annotations.
 */
export function renderPairedDiffSvg({ pairs = [], stats = null, title = "按种子配对净效用差值 (分)" }) {
  if (!pairs.length) {
    return `<div class="empty-state">暂无配对差值数据</div>`;
  }
  const width = 620;
  const height = 215;
  const padL = 56;
  const padR = 16;
  const padT = 20;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const vals = pairs.map((p) => Number(p.diff_fen || 0));
  const maxAbs = Math.max(100, ...vals.map((v) => Math.abs(v)));
  const yMax = Math.ceil((maxAbs * 1.15) / 100) * 100;
  const yMin = -yMax;

  const yOf = (v) => padT + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
  const zeroY = yOf(0);
  const stepX = plotW / pairs.length;
  const barW = Math.max(4, Math.min(26, stepX * 0.68));

  let grid = "";
  for (const val of [yMin, yMin / 2, 0, yMax / 2, yMax]) {
    const y = yOf(val);
    grid += `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${width - padR}" y2="${y.toFixed(1)}" stroke="${val === 0 ? "#94a3b8" : "#1e2b42"}" stroke-width="${val === 0 ? 1.4 : 1}" />
      <text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" fill="#647794" font-size="10" font-family="ui-monospace, monospace">${val > 0 ? "+" : ""}${Math.round(val)}</text>
    `;
  }

  let bars = "";
  pairs.forEach((p, idx) => {
    const v = Number(p.diff_fen || 0);
    const cx = padL + idx * stepX + stepX / 2;
    const x = cx - barW / 2;
    const yVal = yOf(v);
    const yTop = Math.min(zeroY, yVal);
    const h = Math.max(2, Math.abs(yVal - zeroY));
    const fill = v > 0 ? "#10b981" : v < 0 ? "#f43f5e" : "#64748b";
    bars += `<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="${fill}" rx="1.5"><title>seed=${p.master_seed} (${p.agent_id}): ${v >= 0 ? "+" : ""}${v}分</title></rect>`;
    if (pairs.length <= 15 || idx % 5 === 0 || idx === pairs.length - 1) {
      bars += `<text x="${cx.toFixed(1)}" y="${height - 12}" text-anchor="middle" fill="#647794" font-size="9.5" font-family="ui-monospace, monospace">${p.master_seed}</text>`;
    }
  });

  let meanOverlay = "";
  if (stats && stats.mean !== null && stats.mean !== undefined) {
    const my = yOf(stats.mean);
    meanOverlay = `
      <line x1="${padL}" y1="${my.toFixed(1)}" x2="${width - padR}" y2="${my.toFixed(1)}" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="5 3" />
      <text x="${width - padR - 4}" y="${Math.max(padT + 10, my - 5).toFixed(1)}" text-anchor="end" fill="#fbbf24" font-size="10" font-weight="700" font-family="ui-monospace, monospace">
        均值 ${stats.mean >= 0 ? "+" : ""}${stats.mean}分 · 95%CI [${stats.ci95_low}, ${stats.ci95_high}]
      </text>
    `;
  }

  return `
    <div class="chart-legend">
      <span class="legend-item"><strong>${title}</strong></span>
      <span class="legend-item"><span class="legend-line" style="background:#10b981"></span>正差值</span>
      <span class="legend-item"><span class="legend-line" style="background:#f43f5e"></span>负差值</span>
      <span class="legend-item"><span class="legend-line" style="background:#f59e0b"></span>均值差</span>
      <span class="legend-item text-muted">n=${pairs.length} 种子（模拟数据）</span>
    </div>
    <svg viewBox="0 0 ${width} ${height}" width="100%" height="215" role="img" aria-label="按种子配对差值柱图">
      ${grid}
      ${bars}
      ${meanOverlay}
      <text x="${width / 2}" y="${height - 1}" text-anchor="middle" fill="#647794" font-size="9">主种子 master_seed</text>
    </svg>
  `;
}
