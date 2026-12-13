import {
  escapeHtml,
  closeLabel,
  feeStatusLabel,
  formatDollars,
  formatMoney,
  formatPct,
  formatR,
  formatShortDate,
  pnlClass,
  strategyLabel,
} from "./format.js";

export function createTradeDrawer({ token }) {
  const backdrop = document.querySelector("[data-drawer-backdrop]");
  const drawer = document.querySelector("[data-trade-drawer]");
  const titleEl = document.querySelector("[data-drawer-title]");
  const statusEl = document.querySelector("[data-drawer-status]");
  const subEl = document.querySelector("[data-drawer-sub]");
  const bodyEl = document.querySelector("[data-drawer-body]");
  const closeBtn = document.querySelector("[data-drawer-close]");

  let activeRequest = 0;
  let lastTrigger = null;

  function close() {
    drawer.hidden = true;
    backdrop.hidden = true;
    document.body.style.overflow = "";
    if (lastTrigger && typeof lastTrigger.focus === "function" && lastTrigger.isConnected) {
      lastTrigger.focus();
    }
    lastTrigger = null;
  }

  closeBtn.addEventListener("click", close);
  backdrop.addEventListener("click", close);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !drawer.hidden) close();
  });

  function renderDetail(detail) {
    titleEl.textContent = `${detail.symbol || "—"} · ${strategyLabel(detail.strategy_type)}`;
    statusEl.textContent = ["CLOSED", "EXPIRED"].includes(detail.status)
      ? closeLabel(detail) : detail.status || "UNKNOWN";
    statusEl.className = `status-pill ${["OPEN", "ADJUSTED", "REVIEW"].includes(detail.status) ? "open" : ""}`;
    subEl.textContent =
      `Opened ${formatShortDate(detail.opened_at)} → Closed ${detail.closed_at ? formatShortDate(detail.closed_at) : "Open"} · ` +
      `Exp ${detail.expiration || "—"} · ${detail.dte_at_entry ?? "—"} DTE · ` +
      `Hold ${detail.hold_days ?? "—"}d · Qty ${detail.quantity ?? "—"}`;

    const fees = detail.fees;
    const feeTotalText = fees ? formatDollars(fees.total) : feeStatusLabel(detail.fee_match_status);
    const afterCostText = detail.after_cost_pnl !== null && detail.after_cost_pnl !== undefined
      ? formatMoney(detail.after_cost_pnl)
      : "—";
    const rorText = detail.return_on_risk_pct !== null && detail.return_on_risk_pct !== undefined
      ? `${Number(detail.return_on_risk_pct).toFixed(1)}%`
      : "—";

    const feeBreakdownHtml = fees
      ? `<div class="drawer-kv">
           <div><span>Commission</span><strong>${escapeHtml(formatDollars(fees.commission))}</strong></div>
           ${fees.other_fees !== undefined
             ? `<div><span>Other fees incl. rounding (CSV)</span><strong>${escapeHtml(formatDollars(fees.other_fees))}</strong></div>`
             : `<div><span>Clearing fees</span><strong>${escapeHtml(formatDollars(fees.clearing_fees))}</strong></div>
           <div><span>Regulatory fees</span><strong>${escapeHtml(formatDollars(fees.regulatory_fees))}</strong></div>
           <div><span>Index option fees</span><strong>${escapeHtml(formatDollars(fees.proprietary_index_option_fees))}</strong></div>`}
         </div>`
      : `<p><span class="fee-badge ${escapeHtml(detail.fee_match_status)}">${escapeHtml(feeStatusLabel(detail.fee_match_status))}</span> ` +
        `<small>After-cost P/L is left blank unless opening and closing fills are verified with complete fee fields.</small></p>`;

    const vixEntry = detail.entry_vix_prior_close !== null && detail.entry_vix_prior_close !== undefined
      ? `${Number(detail.entry_vix_prior_close).toFixed(2)} (${detail.entry_vix_regime || "—"} on ${detail.entry_vix_date || "—"})`
      : "Unavailable";
    const vixHold = detail.hold_vix_observations > 0
      ? `${Number(detail.hold_vix_low).toFixed(2)} – ${Number(detail.hold_vix_high).toFixed(2)} (${detail.hold_vix_observations} trading days)`
      : "Unavailable";
    const ivrEntry = detail.ivr_entry !== null && detail.ivr_entry !== undefined && Number.isFinite(Number(detail.ivr_entry))
      ? `${Number(detail.ivr_entry).toFixed(1)}%`
      : "—";
    const hasEntrySpot = detail.underlying_price_entry !== null && detail.underlying_price_entry !== undefined && Number.isFinite(Number(detail.underlying_price_entry));
    const hasExitSpot = detail.underlying_price_exit !== null && detail.underlying_price_exit !== undefined && Number.isFinite(Number(detail.underlying_price_exit));
    let underlyingMoveText = "—";
    if (hasEntrySpot && hasExitSpot) {
      const entryPx = Number(detail.underlying_price_entry);
      const exitPx = Number(detail.underlying_price_exit);
      const pctMove = entryPx > 0 ? ((exitPx - entryPx) / entryPx) * 100 : null;
      const pctSuffix = pctMove !== null ? ` (${pctMove >= 0 ? "+" : ""}${pctMove.toFixed(1)}%)` : "";
      underlyingMoveText = `${formatDollars(entryPx)} → ${formatDollars(exitPx)}${pctSuffix}`;
    } else if (hasEntrySpot) {
      underlyingMoveText = `${formatDollars(detail.underlying_price_entry)} → —`;
    } else if (hasExitSpot) {
      underlyingMoveText = `— → ${formatDollars(detail.underlying_price_exit)}`;
    }

    const marks = Array.isArray(detail.marks) ? detail.marks : [];
    const excursion = detail.excursion || { mae: null, mfe: null, mark_count: marks.length };
    const rawMarkCount = excursion.mark_count ?? marks.length;
    const markCount = Number.isFinite(Number(rawMarkCount)) ? Number(rawMarkCount) : marks.length;
    const marksHtml = marks.length
      ? `<table class="drawer-table">
           <thead>
             <tr>
               <th>Date</th>
               <th class="num">Spot</th>
               <th class="num">Mark Val</th>
               <th class="num">Unrealised P/L</th>
               <th class="num">% Max</th>
               <th class="num">DTE</th>
               <th class="num">IVR</th>
               <th>Source</th>
             </tr>
           </thead>
           <tbody>${marks.map((m) => `
             <tr>
               <td>${escapeHtml(m.mark_date || "—")}</td>
               <td class="num">${m.underlying_price !== null && m.underlying_price !== undefined ? escapeHtml(formatDollars(m.underlying_price)) : "—"}</td>
               <td class="num">${m.mark_value !== null && m.mark_value !== undefined ? escapeHtml(formatDollars(m.mark_value)) : "—"}</td>
               <td class="num ${pnlClass(m.unrealised_pnl)}"><strong>${escapeHtml(formatMoney(m.unrealised_pnl))}</strong></td>
               <td class="num ${pnlClass(m.pnl_pct_of_max)}">${escapeHtml(formatPct(m.pnl_pct_of_max))}</td>
               <td class="num">${m.dte_remaining !== null && m.dte_remaining !== undefined ? escapeHtml(String(m.dte_remaining)) : "—"}</td>
               <td class="num">${m.ivr !== null && m.ivr !== undefined ? `${Number(m.ivr).toFixed(1)}%` : "—"}</td>
               <td>${escapeHtml(m.source || "—")}</td>
             </tr>`).join("")}
           </tbody>
         </table>`
      : `<small>No daily marks recorded yet.</small>`;

    const legs = detail.legs || [];
    const legsHtml = legs.length
      ? `<table class="drawer-table">
           <thead><tr><th>Underlying</th><th>Exp</th><th>Type</th><th class="num">Strike</th><th class="num">Qty</th><th class="num">Mult</th></tr></thead>
           <tbody>${legs.map((leg) => `
             <tr>
               <td>${escapeHtml(leg.underlying || detail.symbol)}</td>
               <td>${escapeHtml(leg.expiration || "—")}</td>
               <td>${escapeHtml(String(leg.option_type || "—").toUpperCase())}</td>
               <td class="num">${escapeHtml(leg.strike ?? "—")}</td>
               <td class="num">${escapeHtml(leg.quantity ?? "—")}</td>
               <td class="num">${escapeHtml(leg.multiplier ?? "—")}</td>
             </tr>`).join("")}
           </tbody>
         </table>`
      : `<small>No structured legs recorded in legs_json.</small>`;

    const events = detail.events || [];
    const eventsHtml = events.length
      ? `<ul class="timeline">${events.map((ev) => `
           <li>
             <div class="timeline-head">
               <span>${escapeHtml(ev.event_type || "EVENT")}</span>
               <span>${escapeHtml(formatShortDate(ev.timestamp))}</span>
             </div>
             <div>
               ${ev.realised_pnl !== null && ev.realised_pnl !== undefined ? `Realised: <strong class="${pnlClass(ev.realised_pnl)}">${escapeHtml(formatMoney(ev.realised_pnl))}</strong> · ` : ""}
               ${ev.net_cashflow !== null && ev.net_cashflow !== undefined ? `Cashflow: ${escapeHtml(formatMoney(ev.net_cashflow))}` : ""}
             </div>
             ${ev.notes ? `<small>${escapeHtml(ev.notes)}</small>` : ""}
           </li>`).join("")}
         </ul>`
      : `<small>No lifecycle events recorded in trade_events.</small>`;

    const fills = detail.matched_fills || detail.fills || [];
    const fillsHtml = fills.length
      ? `<table class="drawer-table">
           <thead><tr><th>Executed</th><th>Order</th><th>Contract</th><th>Action</th><th class="num">Qty</th><th class="num">Price</th><th class="num">Comm</th></tr></thead>
           <tbody>${fills.map((f) => `
             <tr>
               <td>${escapeHtml(String(f.executed_at || "—").replace("T", " ").slice(0, 16))}</td>
               <td>${escapeHtml(f.order_id || "—")}</td>
               <td>${escapeHtml(f.symbol || "—")}</td>
               <td>${escapeHtml(f.action || "—")}</td>
               <td class="num">${escapeHtml(f.quantity ?? "—")}</td>
               <td class="num">${f.price !== null && f.price !== undefined ? escapeHtml(formatDollars(f.price)) : "—"}</td>
               <td class="num">${f.fees && f.fees.commission !== null && f.fees.commission !== undefined ? escapeHtml(formatDollars(f.fees.commission)) : "—"}</td>
             </tr>`).join("")}
           </tbody>
         </table>`
      : `<small>No verified fills attached to this trade.</small>`;

    const deriv = detail.pnl_derivation || {};
    const tags = detail.tags || [];
    const tagsHtml = tags.length
      ? `<div class="tag-list">${tags.map((t) => `<span class="tag-pill">${escapeHtml(t)}</span>`).join("")}</div>`
      : "";

    bodyEl.innerHTML = `
      <section class="drawer-section">
        <h3>P&amp;L &amp; Risk Summary</h3>
        <div class="drawer-metrics">
          <div class="drawer-metric">
            <span>Gross P/L</span>
            <strong class="${pnlClass(detail.gross_pnl)}">${escapeHtml(formatMoney(detail.gross_pnl))}</strong>
          </div>
          <div class="drawer-metric">
            <span>Matched Fees</span>
            <strong>${escapeHtml(feeTotalText)}</strong>
          </div>
          <div class="drawer-metric">
            <span>After-Cost P/L</span>
            <strong class="${pnlClass(detail.after_cost_pnl)}">${escapeHtml(afterCostText)}</strong>
          </div>
          <div class="drawer-metric">
            <span>Max Risk</span>
            <strong>${detail.max_risk !== null && detail.max_risk !== undefined ? escapeHtml(formatDollars(detail.max_risk)) : "—"}</strong>
          </div>
          <div class="drawer-metric">
            <span>R-Multiple (Gross)</span>
            <strong class="${pnlClass(detail.r_multiple)}">${escapeHtml(formatR(detail.r_multiple))}</strong>
          </div>
          <div class="drawer-metric">
            <span>Return on Risk</span>
            <strong class="${pnlClass(detail.return_on_risk_pct)}">${escapeHtml(rorText)}</strong>
          </div>
        </div>
      </section>

      <section class="drawer-section">
        <h3>Fee Breakdown &amp; Derivation</h3>
        ${feeBreakdownHtml}
        <div class="drawer-kv" style="margin-top:8px">
          <div><span>Journal P/L Source</span><strong>${escapeHtml(deriv.journal_source || "UNKNOWN")}</strong></div>
          <div><span>Opening / Closing Cashflow</span><strong>${escapeHtml(formatMoney(deriv.opening_cashflow))} / ${escapeHtml(formatMoney(deriv.closing_cashflow))}</strong></div>
        </div>
      </section>

      <section class="drawer-section" data-drawer-market-context>
        <h3>Market Context</h3>
        <div class="drawer-kv">
          <div><span>Prior-Close Entry VIX</span><strong>${escapeHtml(vixEntry)}</strong></div>
          <div><span>Hold-Period VIX Range</span><strong>${escapeHtml(vixHold)}</strong></div>
          <div><span>Entry IVR</span><strong>${escapeHtml(ivrEntry)}</strong></div>
          <div><span>Underlying Entry / Exit</span><strong>${escapeHtml(underlyingMoveText)}</strong></div>
        </div>
      </section>

      <section class="drawer-section" data-drawer-marks>
        <h3>Daily Marks &amp; Excursion (${markCount})</h3>
        <div class="drawer-metrics" style="margin-bottom:8px">
          <div class="drawer-metric">
            <span>MAE (Worst Unrealised)</span>
            <strong class="${pnlClass(excursion.mae)}">${escapeHtml(formatMoney(excursion.mae))}</strong>
          </div>
          <div class="drawer-metric">
            <span>MFE (Best Unrealised)</span>
            <strong class="${pnlClass(excursion.mfe)}">${escapeHtml(formatMoney(excursion.mfe))}</strong>
          </div>
          <div class="drawer-metric">
            <span>Marks Recorded</span>
            <strong>${markCount}</strong>
          </div>
        </div>
        ${marksHtml}
      </section>

      <section class="drawer-section">
        <h3>Trade Legs (${legs.length})</h3>
        ${legsHtml}
      </section>

      <section class="drawer-section">
        <h3>Lifecycle Events Timeline (${events.length})</h3>
        ${eventsHtml}
      </section>

      <section class="drawer-section">
        <h3>Verified Transactions (${fills.length})</h3>
        <div style="overflow-x:auto">${fillsHtml}</div>
      </section>

      <section class="drawer-section">
        <h3>Tags &amp; Notes</h3>
        ${tagsHtml}
        <div class="notes-box">${detail.notes ? escapeHtml(detail.notes) : "No notes recorded."}</div>
      </section>
    `;
  }

  async function open(tradeId) {
    if (!tradeId) return;
    if (document.activeElement && document.activeElement !== document.body && !drawer.contains(document.activeElement)) {
      lastTrigger = document.activeElement;
    }
    const reqId = ++activeRequest;
    backdrop.hidden = false;
    drawer.hidden = false;
    document.body.style.overflow = "hidden";
    closeBtn.focus();
    titleEl.textContent = "Loading trade…";
    statusEl.textContent = "";
    subEl.textContent = tradeId;
    bodyEl.innerHTML = '<div class="empty-state">Fetching trade details…</div>';

    try {
      const response = await fetch(`/api/other/trades/${encodeURIComponent(tradeId)}`, {
        headers: { "X-Dashboard-Token": token },
        cache: "no-store",
      });
      const payload = await response.json();
      if (reqId !== activeRequest) return;
      if (!response.ok) throw new Error(payload.error || "Could not load trade detail.");
      renderDetail(payload);
    } catch (error) {
      if (reqId !== activeRequest) return;
      titleEl.textContent = "Trade unavailable";
      bodyEl.innerHTML = `<div class="error-banner">${escapeHtml(error.message || "Failed to load trade detail.")}</div>`;
    }
  }

  return { open, close };
}
