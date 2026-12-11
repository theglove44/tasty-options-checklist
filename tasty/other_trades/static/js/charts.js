import { escapeHtml, formatMoney, strategyLabel } from "./format.js";

export function renderEquityChart(container, series, { onSelectTrade }) {
  if (!series.length) {
    container.innerHTML = '<div class="empty-state">No closed trades with known P/L match the active filters.</div>';
    return;
  }

  const width = 920;
  const height = 240;
  const pad = { top: 18, right: 20, bottom: 30, left: 64 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const vals = [0, ...series.map((p) => p.cum), ...series.map((p) => p.dd)];
  let minY = Math.min(...vals);
  let maxY = Math.max(...vals);
  if (minY === maxY) {
    minY -= 100;
    maxY += 100;
  }
  const marginY = (maxY - minY) * 0.08;
  minY -= marginY;
  maxY += marginY;

  const xFor = (i) =>
    series.length === 1 ? pad.left + plotW / 2 : pad.left + (i / (series.length - 1)) * plotW;
  const yFor = (v) => pad.top + ((maxY - v) / (maxY - minY)) * plotH;
  const zeroY = yFor(0);

  const equityPoints = series.map((p, i) => `${xFor(i).toFixed(1)},${yFor(p.cum).toFixed(1)}`).join(" ");
  const ddPolygon = [
    `${xFor(0).toFixed(1)},${zeroY.toFixed(1)}`,
    ...series.map((p, i) => `${xFor(i).toFixed(1)},${yFor(p.dd).toFixed(1)}`),
    `${xFor(series.length - 1).toFixed(1)},${zeroY.toFixed(1)}`,
  ].join(" ");

  const ticks = 4;
  const gridLines = [];
  for (let i = 0; i <= ticks; i += 1) {
    const val = minY + ((maxY - minY) * i) / ticks;
    const y = yFor(val);
    gridLines.push(
      `<line x1="${pad.left}" x2="${width - pad.right}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#ece9e1" stroke-width="1"/>` +
      `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end">${escapeHtml(formatMoney(Math.round(val)))}</text>`
    );
  }

  const labelIndices = series.length <= 5
    ? series.map((_, i) => i)
    : [0, Math.floor((series.length - 1) / 3), Math.floor(((series.length - 1) * 2) / 3), series.length - 1];
  const uniqueLabelIndices = [...new Set(labelIndices)];
  const xLabels = uniqueLabelIndices
    .map((idx) => `<text x="${xFor(idx).toFixed(1)}" y="${height - 8}" text-anchor="middle">${escapeHtml(series[idx].closed_at)}</text>`)
    .join("");

  const dots = series
    .map((p, i) => {
      const fill = p.gross_pnl >= 0 ? "#0b7a4b" : "#b42318";
      return `<circle class="chart-point" cx="${xFor(i).toFixed(1)}" cy="${yFor(p.cum).toFixed(1)}" r="4" fill="${fill}" stroke="#ffffff" stroke-width="1.5" data-point-idx="${i}" data-trade-id="${escapeHtml(p.trade_id)}" tabindex="0" role="button" aria-label="${escapeHtml(`${p.symbol} ${p.closed_at} ${formatMoney(p.gross_pnl)}`)}"/>`;
    })
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Cumulative realised gross P/L and drawdown">
      ${gridLines.join("")}
      <line x1="${pad.left}" x2="${width - pad.right}" y1="${zeroY.toFixed(1)}" y2="${zeroY.toFixed(1)}" stroke="#b8b3a6" stroke-dasharray="4 3" stroke-width="1"/>
      <polygon points="${ddPolygon}" fill="rgba(180, 35, 24, 0.14)"/>
      <polyline fill="none" stroke="#1d4f7a" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" points="${equityPoints}"/>
      ${dots}
      ${xLabels}
    </svg>
    <div class="chart-tooltip" data-chart-tooltip hidden></div>
  `;

  const tooltip = container.querySelector("[data-chart-tooltip]");
  const showTip = (target) => {
    const idx = Number(target.dataset.pointIdx);
    const pt = series[idx];
    if (!pt) return;
    tooltip.innerHTML = `
      <strong>${escapeHtml(pt.symbol)} · ${escapeHtml(strategyLabel(pt.strategy_type))}</strong>
      <div>Closed ${escapeHtml(pt.closed_at)}</div>
      <div>Trade Gross P/L: <b>${escapeHtml(formatMoney(pt.gross_pnl))}</b></div>
      <div>Cumulative: <b>${escapeHtml(formatMoney(pt.cum))}</b> · DD: ${escapeHtml(formatMoney(pt.dd))}</div>
      <div style="opacity:.75;margin-top:2px">Click to inspect trade</div>
    `;
    tooltip.hidden = false;
    const wrapRect = container.getBoundingClientRect();
    const dotRect = target.getBoundingClientRect();
    const left = Math.min(Math.max(dotRect.left - wrapRect.left + 12, 8), Math.max(wrapRect.width - 210, 8));
    const top = Math.max(dotRect.top - wrapRect.top - 78, 6);
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  };

  container.querySelectorAll(".chart-point").forEach((el) => {
    el.addEventListener("mouseenter", () => showTip(el));
    el.addEventListener("focus", () => showTip(el));
    el.addEventListener("mouseleave", () => { tooltip.hidden = true; });
    el.addEventListener("blur", () => { tooltip.hidden = true; });
    el.addEventListener("click", () => {
      if (onSelectTrade) onSelectTrade(el.dataset.tradeId);
    });
    el.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (onSelectTrade) onSelectTrade(el.dataset.tradeId);
      }
    });
  });
}
