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
