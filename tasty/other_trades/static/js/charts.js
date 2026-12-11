import { escapeHtml, formatMoney, formatPct, strategyLabel } from "./format.js";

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

export function renderHistogramChart(container, { buckets, sample, emptyMessage, ariaLabel }) {
  if (!sample || !buckets.length) {
    container.innerHTML = `<div class="empty-state">${escapeHtml(emptyMessage || "No trades match the active filters.")}</div>`;
    return;
  }

  const width = 560;
  const height = 225;
  const pad = { top: 24, right: 16, bottom: 38, left: 38 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const maxCount = Math.max(...buckets.map((b) => b.count), 1);
  const yMax = Math.max(Math.ceil(maxCount * 1.18), maxCount + 1);
  const yFor = (v) => pad.top + ((yMax - v) / yMax) * plotH;
  const baseY = yFor(0);

  const ticks = Math.min(4, yMax);
  const gridLines = [];
  for (let i = 0; i <= ticks; i += 1) {
    const val = Math.round((yMax * i) / ticks);
    const y = yFor(val);
    gridLines.push(
      `<line x1="${pad.left}" x2="${width - pad.right}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#ece9e1" stroke-width="1"/>` +
      `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end">${val}</text>`
    );
  }

  const slotW = plotW / buckets.length;
  const barW = Math.min(Math.max(slotW * 0.62, 16), 54);
  const bars = buckets
    .map((b, i) => {
      const cx = pad.left + slotW * (i + 0.5);
      const x = cx - barW / 2;
      const y = yFor(b.count);
      const h = Math.max(baseY - y, b.count > 0 ? 3 : 0);
      const fill = b.tone === "loss" ? "#d6564a" : "#319b6c";
      const countText = b.count > 0
        ? `<text x="${cx.toFixed(1)}" y="${(y - 6).toFixed(1)}" text-anchor="middle" class="bar-count">${b.count}</text>`
        : "";
      return `
        <g class="hist-bar" data-bucket-idx="${i}" tabindex="0" role="img" aria-label="${escapeHtml(`${b.label}: ${b.count} trades, Gross ${formatMoney(b.grossNet)}`)}">
          <rect x="${x.toFixed(1)}" y="${(baseY - h).toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="4" fill="${fill}" opacity="${b.count > 0 ? "0.9" : "0.15"}"/>
          ${countText}
          <text x="${cx.toFixed(1)}" y="${height - 12}" text-anchor="middle">${escapeHtml(b.label)}</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(ariaLabel || "Distribution histogram")}">
      ${gridLines.join("")}
      <line x1="${pad.left}" x2="${width - pad.right}" y1="${baseY.toFixed(1)}" y2="${baseY.toFixed(1)}" stroke="#b8b3a6" stroke-width="1"/>
      ${bars}
    </svg>
    <div class="chart-tooltip" data-chart-tooltip hidden></div>
  `;

  const tooltip = container.querySelector("[data-chart-tooltip]");
  const showTip = (target) => {
    const idx = Number(target.dataset.bucketIdx);
    const b = buckets[idx];
    if (!b) return;
    tooltip.innerHTML = `
      <strong>${escapeHtml(b.label)}${b.rorLabel ? ` · ${escapeHtml(b.rorLabel)}` : ""}</strong>
      <div>Trades: <b>${b.count}</b> (${escapeHtml(formatPct(b.share))})</div>
      <div>Bucket Gross P/L: <b>${escapeHtml(formatMoney(b.grossNet))}</b></div>
    `;
    tooltip.hidden = false;
    const wrapRect = container.getBoundingClientRect();
    const barRect = target.getBoundingClientRect();
    const left = Math.min(Math.max(barRect.left - wrapRect.left + barRect.width / 2 - 80, 8), Math.max(wrapRect.width - 190, 8));
    const top = Math.max(barRect.top - wrapRect.top - 64, 6);
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  };

  container.querySelectorAll(".hist-bar").forEach((el) => {
    el.addEventListener("mouseenter", () => showTip(el));
    el.addEventListener("focus", () => showTip(el));
    el.addEventListener("mouseleave", () => { tooltip.hidden = true; });
    el.addEventListener("blur", () => { tooltip.hidden = true; });
  });
}

const OUTCOME_COLORS = {
  early: "#0b7a4b",
  expiry: "#1d4f7a",
  loss: "#b42318",
};

const OUTCOME_LABELS = {
  early: "Early Close (Profit)",
  expiry: "Held to Expiry (Profit)",
  loss: "Closed at Loss",
};

export function renderCaptureScatterChart(container, points, { onSelectTrade }) {
  if (!points.length) {
    container.innerHTML = '<div class="empty-state">No closed trades with both hold days and profit capture match the active filters.</div>';
    return;
  }

  const width = 920;
  const height = 260;
  const pad = { top: 20, right: 24, bottom: 38, left: 56 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const maxHold = Math.max(...points.map((p) => p.hold_days), 5);
  const xMax = Math.ceil(maxHold * 1.08);
  const caps = points.map((p) => p.capturePct);
  let minY = Math.min(-25, ...caps);
  let maxY = Math.max(100, ...caps);
  const yPad = (maxY - minY) * 0.08;
  minY = Math.floor((minY - yPad) / 10) * 10;
  maxY = Math.ceil((maxY + yPad) / 10) * 10;

  const xFor = (days) => pad.left + (days / xMax) * plotW;
  const yFor = (pct) => pad.top + ((maxY - pct) / (maxY - minY)) * plotH;

  const yTicks = 4;
  const gridLines = [];
  for (let i = 0; i <= yTicks; i += 1) {
    const val = minY + ((maxY - minY) * i) / yTicks;
    const y = yFor(val);
    gridLines.push(
      `<line x1="${pad.left}" x2="${width - pad.right}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#ece9e1" stroke-width="1"/>` +
      `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end">${Math.round(val)}%</text>`
    );
  }

  const xTicks = 5;
  const xLabels = [];
  for (let i = 0; i <= xTicks; i += 1) {
    const days = Math.round((xMax * i) / xTicks);
    const x = xFor(days);
    xLabels.push(
      `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${pad.top}" y2="${height - pad.bottom}" stroke="#f3f1eb" stroke-width="1"/>` +
      `<text x="${x.toFixed(1)}" y="${height - 16}" text-anchor="middle">${days}d</text>`
    );
  }

  const zeroY = yFor(0);
  const fiftyY = yFor(50);
  const refLines = [
    `<line x1="${pad.left}" x2="${width - pad.right}" y1="${zeroY.toFixed(1)}" y2="${zeroY.toFixed(1)}" stroke="#b8b3a6" stroke-dasharray="4 3" stroke-width="1"/>`,
    fiftyY >= pad.top && fiftyY <= height - pad.bottom
      ? `<line x1="${pad.left}" x2="${width - pad.right}" y1="${fiftyY.toFixed(1)}" y2="${fiftyY.toFixed(1)}" stroke="#319b6c" stroke-dasharray="3 4" stroke-width="1" opacity="0.65"/>` +
        `<text x="${width - pad.right - 4}" y="${(fiftyY - 4).toFixed(1)}" text-anchor="end" style="fill:#0b7a4b;font-size:10px">50% target</text>`
      : "",
  ].join("");

  const dots = points
    .map((p, i) => {
      const fill = OUTCOME_COLORS[p.outcome] || "#475467";
      return `<circle class="chart-point scatter-point" cx="${xFor(p.hold_days).toFixed(1)}" cy="${yFor(p.capturePct).toFixed(1)}" r="5" fill="${fill}" fill-opacity="0.86" stroke="#ffffff" stroke-width="1.5" data-point-idx="${i}" data-trade-id="${escapeHtml(p.trade_id)}" tabindex="0" role="button" aria-label="${escapeHtml(`${p.symbol} ${p.hold_days}d hold ${p.capturePct}% capture ${formatMoney(p.gross_pnl)}`)}"/>`;
    })
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Profit capture versus hold days scatter plot">
      ${gridLines.join("")}
      ${xLabels.join("")}
      ${refLines}
      ${dots}
      <text x="${(pad.left + plotW / 2).toFixed(1)}" y="${height - 2}" text-anchor="middle" style="font-size:10.5px">Hold Days</text>
    </svg>
    <div class="chart-tooltip" data-chart-tooltip hidden></div>
  `;

  const tooltip = container.querySelector("[data-chart-tooltip]");
  const showTip = (target) => {
    const idx = Number(target.dataset.pointIdx);
    const pt = points[idx];
    if (!pt) return;
    tooltip.innerHTML = `
      <strong>${escapeHtml(pt.symbol)} · ${escapeHtml(strategyLabel(pt.strategy_type))}</strong>
      <div>${escapeHtml(OUTCOME_LABELS[pt.outcome] || pt.outcome)} · Closed ${escapeHtml(pt.closed_at)}</div>
      <div>Hold: <b>${pt.hold_days}d</b> · Capture: <b>${pt.capturePct.toFixed(1)}%</b></div>
      <div>Gross P/L: <b>${escapeHtml(formatMoney(pt.gross_pnl))}</b>${pt.dte_at_close !== null ? ` · DTE at close: ${pt.dte_at_close}d` : ""}</div>
      <div style="opacity:.75;margin-top:2px">Click to inspect trade</div>
    `;
    tooltip.hidden = false;
    const wrapRect = container.getBoundingClientRect();
    const dotRect = target.getBoundingClientRect();
    const left = Math.min(Math.max(dotRect.left - wrapRect.left + 12, 8), Math.max(wrapRect.width - 230, 8));
    const top = Math.max(dotRect.top - wrapRect.top - 86, 6);
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  };

  container.querySelectorAll(".scatter-point").forEach((el) => {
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
