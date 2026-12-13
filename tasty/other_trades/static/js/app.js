import {
  renderCaptureScatterChart,
  renderEquityChart,
  renderHistogramChart,
  renderNlvVsPnlChart,
  renderRollingExpectancyChart,
  renderSimulatedEquityChart,
} from "./charts.js";
import { createTradeDrawer } from "./drawer.js";
import {
  escapeHtml,
  closeLabel,
  feeStatusLabel,
  formatDollars,
  formatMoney,
  formatPct,
  formatPf,
  formatR,
  formatShortDate,
  pnlClass,
  strategyLabel,
} from "./format.js";
import {
  buildPivotMatrix,
  cellGlobalFilterPatch,
  computeBootstrapCI,
  formatPivotMetric,
  metricIntensity,
  metricTone,
  pivotCellKey,
  PIVOT_DIMENSIONS,
  PIVOT_METRICS,
} from "./pivot.js";
import {
  biasLabel,
  computeDrawdownAndNlvSeries,
  computeEntryHourBreakdown,
  computeOpenExposureConcentration,
  computePostLossSizing,
  computeRollChainComparison,
  computeRollingExpectancy,
} from "./risk.js";
import {
  buildPerformanceReportQuery,
  computeCloseMonthGrid,
  computeYearSummary,
  computeYoyBridge,
  discoverClosedYears,
  discoverTradeYears,
} from "./reports.js";
import {
  discoverRuleOptions,
  ruleLabel,
  simulateExclusionRules,
  SIMULATOR_DIMENSIONS,
} from "./simulator.js";
import {
  ALLOWED_TABS,
  applyFilters,
  buildCalendarWeeks,
  computeCapitalEfficiency,
  computeCaptureHoldScatter,
  computeEquitySeries,
  computeExitBreakdown,
  computeFeeDragSummary,
  computeProfitCaptureHistogram,
  computeRMultipleHistogram,
  computeSummary,
  defaultFilters,
  discoverPeriods,
  groupByStrategy,
  readFiltersFromUrl,
  resolveCalendarMonth,
  shiftMonth,
  TERMINAL_STATUSES,
  writeFiltersToUrl,
} from "./state.js";

const token = document.documentElement.dataset.uploadToken || "";
const drawer = createTradeDrawer({ token });

const state = {
  allTrades: [],
  account: null,
  filters: readFiltersFromUrl(),
  sort: { key: "closed_at", dir: "desc" },
  calMonth: null,
  explore: {
    rowDim: "strategy",
    colDim: "dte",
    metric: "expectancy",
    selectedCell: null,
  },
  simulate: {
    dim: "strategy",
    rules: [],
    nextRuleId: 1,
  },
  reports: {
    closeMonthYear: null,
    yoyBase: null,
    yoyCurr: null,
    currentReport: null,
  },
};

const els = {
  scopeCount: document.querySelector("[data-scope-count]"),
  coverageItems: document.querySelector("[data-coverage-items]"),
  periodSeg: document.querySelector("[data-period-seg]"),
  filterInputs: [...document.querySelectorAll("[data-filter]")],
  chipsRow: document.querySelector("[data-active-chips-row]"),
  chipsList: document.querySelector("[data-active-chips]"),
  clearFilters: document.querySelector("[data-clear-filters]"),
  tabs: [...document.querySelectorAll("[data-tab]")],
  panels: [...document.querySelectorAll("[data-panel]")],
  errorBanner: document.querySelector("[data-error-banner]"),
  kpiGrid: document.querySelector("[data-kpi-grid]"),
  equityChart: document.querySelector("[data-equity-chart]"),
  strategyRank: document.querySelector("[data-strategy-rank]"),
  recentTrades: document.querySelector("[data-recent-trades]"),
  exitsKpiGrid: document.querySelector("[data-exits-kpi-grid]"),
  captureHist: document.querySelector("[data-capture-hist]"),
  captureHistSub: document.querySelector("[data-capture-hist-sub]"),
  exitBreakdown: document.querySelector("[data-exit-breakdown]"),
  captureScatter: document.querySelector("[data-capture-scatter]"),
  rmultHist: document.querySelector("[data-rmult-hist]"),
  rmultHistSub: document.querySelector("[data-rmult-hist-sub]"),
  capitalEfficiency: document.querySelector("[data-capital-efficiency]"),
  feeDragCoverage: document.querySelector("[data-fee-drag-coverage]"),
  feeDragMetrics: document.querySelector("[data-fee-drag-metrics]"),
  feeFlippedBlock: document.querySelector("[data-fee-flipped-block]"),
  exploreKpiGrid: document.querySelector("[data-explore-kpi-grid]"),
  pivotRow: document.querySelector("[data-pivot-row]"),
  pivotCol: document.querySelector("[data-pivot-col]"),
  pivotSwap: document.querySelector("[data-pivot-swap]"),
  pivotMetric: document.querySelector("[data-pivot-metric]"),
  pivotNote: document.querySelector("[data-pivot-note]"),
  pivotMatrix: document.querySelector("[data-pivot-matrix]"),
  pivotDetail: document.querySelector("[data-pivot-detail]"),
  riskKpiGrid: document.querySelector("[data-risk-kpi-grid]"),
  rollingSub: document.querySelector("[data-rolling-sub]"),
  rollingChart: document.querySelector("[data-rolling-chart]"),
  rollComparison: document.querySelector("[data-roll-comparison]"),
  rolledTradesList: document.querySelector("[data-rolled-trades-list]"),
  postLossSizing: document.querySelector("[data-post-loss-sizing]"),
  entryHourSub: document.querySelector("[data-entry-hour-sub]"),
  entryHourBreakdown: document.querySelector("[data-entry-hour-breakdown]"),
  nlvSub: document.querySelector("[data-nlv-sub]"),
  nlvChart: document.querySelector("[data-nlv-chart]"),
  ddRecoveryMetrics: document.querySelector("[data-dd-recovery-metrics]"),
  exposureSub: document.querySelector("[data-exposure-sub]"),
  exposureGroups: document.querySelector("[data-exposure-groups]"),
  openTradesTable: document.querySelector("[data-open-trades-table]"),
  simDim: document.querySelector("[data-sim-dim]"),
  simVal: document.querySelector("[data-sim-val]"),
  simAdd: document.querySelector("[data-sim-add]"),
  simClear: document.querySelector("[data-sim-clear]"),
  simRules: document.querySelector("[data-sim-rules]"),
  simKpis: document.querySelector("[data-sim-kpis]"),
  simChartSub: document.querySelector("[data-sim-chart-sub]"),
  simChart: document.querySelector("[data-sim-chart]"),
  simExcludedTitle: document.querySelector("[data-sim-excluded-title]"),
  simExcludedList: document.querySelector("[data-sim-excluded-list]"),
  closeMonthYear: document.querySelector("[data-close-month-year]"),
  closeMonthSub: document.querySelector("[data-close-month-sub]"),
  closeMonthGrid: document.querySelector("[data-close-month-grid]"),
  yoyControls: document.querySelector("[data-yoy-controls]"),
  yoyBase: document.querySelector("[data-yoy-base]"),
  yoyCurr: document.querySelector("[data-yoy-curr]"),
  yoySub: document.querySelector("[data-yoy-sub]"),
  yoyBody: document.querySelector("[data-yoy-body]"),
  buildReportBtn: document.querySelector("[data-build-report]"),
  reportBackdrop: document.querySelector("[data-report-backdrop]"),
  reportModal: document.querySelector("[data-report-modal]"),
  reportTitle: document.querySelector("[data-report-title]"),
  reportMeta: document.querySelector("[data-report-meta]"),
  reportNote: document.querySelector("[data-report-note]"),
  reportFrame: document.querySelector("[data-report-frame]"),
  reportDownloadHtml: document.querySelector("[data-report-download-html]"),
  reportDownloadMd: document.querySelector("[data-report-download-md]"),
  reportPrint: document.querySelector("[data-report-print]"),
  reportClose: document.querySelector("[data-report-close]"),
  journalBody: document.querySelector("[data-journal-body]"),
  journalCaption: document.querySelector("[data-journal-caption]"),
  sortHeaders: [...document.querySelectorAll("th[data-sort]")],
  calPrev: document.querySelector("[data-cal-prev]"),
  calNext: document.querySelector("[data-cal-next]"),
  calTitle: document.querySelector("[data-cal-title]"),
  calSubtitle: document.querySelector("[data-cal-subtitle]"),
  calGrid: document.querySelector("[data-calendar-grid]"),
  syncBtn: document.querySelector("[data-sync-journal]"),
  syncStatus: document.querySelector("[data-sync-status]"),
};

function populateFilterOptions(trades) {
  const strategies = [...new Set(trades.map((t) => t.strategy_type).filter(Boolean))].sort();
  const symbols = [...new Set(trades.map((t) => String(t.symbol || "").toUpperCase()).filter(Boolean))].sort();
  const vixRegimes = [...new Set(trades.map((t) => t.entry_vix_regime || "Unknown"))].sort();

  const fillSelect = (name, items, allLabel, labelFn = (x) => x) => {
    const select = document.querySelector(`[data-filter="${name}"]`);
    if (!select) return;
    select.innerHTML = `<option value="">${escapeHtml(allLabel)}</option>` +
      items.map((v) => `<option value="${escapeHtml(v)}">${escapeHtml(labelFn(v))}</option>`).join("");
  };

  fillSelect("strategy", strategies, "All strategies", strategyLabel);
  fillSelect("symbol", symbols, "All symbols");
  fillSelect("vix", vixRegimes, "All VIX regimes");

  const periods = discoverPeriods(trades);
  els.periodSeg.innerHTML = periods
    .map(
      (p) =>
        `<button type="button" data-period="${escapeHtml(p.key)}" aria-pressed="${String(state.filters.period === p.key)}">${escapeHtml(p.label)}</button>`
    )
    .join("");

  els.periodSeg.querySelectorAll("[data-period]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filters.period = btn.dataset.period;
      renderAll(true);
    });
  });
}

function syncFilterControls() {
  els.periodSeg.querySelectorAll("[data-period]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.period === state.filters.period));
  });
  for (const input of els.filterInputs) {
    const key = input.dataset.filter;
    if (input.value !== (state.filters[key] || "")) {
      input.value = state.filters[key] || "";
    }
  }
}

function renderCoverage(filtered) {
  const cov = state.account?.coverage;
  const closed = filtered.filter((t) => TERMINAL_STATUSES.has(t.status));
  const knownPnl = closed.filter((t) => t.coverage?.known_pnl).length;
  const feeMatched = closed.filter((t) => t.coverage?.known_pnl && t.coverage?.fees_matched).length;
  const maxRisk = filtered.filter((t) => t.coverage?.max_risk).length;
  const entryVix = filtered.filter((t) => t.coverage?.entry_vix).length;

  const items = [
    { label: "Known P/L", covered: knownPnl, eligible: closed.length },
    { label: "Verified Fees", covered: feeMatched, eligible: knownPnl },
    { label: "Max Risk", covered: maxRisk, eligible: filtered.length },
    { label: "Prior-Close VIX", covered: entryVix, eligible: filtered.length },
  ];

  const tier = (covered, eligible) => {
    if (!eligible) return "";
    const ratio = covered / eligible;
    if (ratio >= 0.9) return "good";
    if (ratio >= 0.5) return "partial";
    return "low";
  };

  els.coverageItems.innerHTML = items
    .map((item) => {
      const pct = item.eligible ? `${Math.round((item.covered / item.eligible) * 100)}%` : "—";
      return `<span class="cov-pill ${tier(item.covered, item.eligible)}"><i class="cov-dot"></i>${escapeHtml(item.label)}: <strong>${item.covered}/${item.eligible}</strong> (${pct})</span>`;
    })
    .join("") +
    (cov && state.account?.snapshots?.length
      ? `<span class="cov-pill good"><i class="cov-dot"></i>NLV Snapshots: <strong>${state.account.snapshots.length}</strong></span>`
      : "");
}

function renderActiveChips() {
  const labels = {
    period: (v) => `Period: ${v.toUpperCase()}`,
    strategy: (v) => `Strategy: ${strategyLabel(v)}`,
    symbol: (v) => `Symbol: ${v}`,
    dte: (v) => `DTE: ${v}`,
    vix: (v) => `VIX: ${v}`,
    status: (v) => `Status: ${v}`,
    q: (v) => `Search: "${v}"`,
  };
  const active = [];
  for (const [key, fmt] of Object.entries(labels)) {
    const val = state.filters[key];
    if (!val || (key === "period" && val === "all")) continue;
    active.push({ key, text: fmt(val) });
  }
  els.chipsRow.hidden = active.length === 0;
  els.chipsList.innerHTML = active
    .map(
      (chip) =>
        `<button type="button" class="filter-chip" data-remove-filter="${escapeHtml(chip.key)}">${escapeHtml(chip.text)} ✕</button>`
    )
    .join("");
  els.chipsList.querySelectorAll("[data-remove-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.removeFilter;
      state.filters[key] = key === "period" ? "all" : "";
      renderAll(true);
    });
  });
}

function renderOverview(filtered) {
  const summary = computeSummary(filtered);
  const afterCostVal = summary.afterCostNet !== null ? formatMoney(summary.afterCostNet) : "—";
  const afterCostSub = summary.verifiedFeeCount
    ? `${summary.verifiedFeeCount}/${summary.knownPnlCount} fee-verified · ${formatDollars(summary.totalFees)} fees`
    : "No fee-verified closes in view";

  els.kpiGrid.innerHTML = `
    <div class="kpi">
      <span class="kpi-label">Gross Realised P/L</span>
      <strong class="kpi-val ${pnlClass(summary.grossNet)}">${escapeHtml(formatMoney(summary.grossNet))}</strong>
      <span class="kpi-sub">${summary.knownPnlCount} closed w/ P/L · gross of fees</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">After-Cost P/L (Verified)</span>
      <strong class="kpi-val ${pnlClass(summary.afterCostNet)}">${escapeHtml(afterCostVal)}</strong>
      <span class="kpi-sub">${escapeHtml(afterCostSub)}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Win Rate</span>
      <strong class="kpi-val">${escapeHtml(formatPct(summary.winRate))}</strong>
      <span class="kpi-sub">Break-even: ${escapeHtml(formatPct(summary.breakeven))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Expectancy / Avg R</span>
      <strong class="kpi-val ${pnlClass(summary.expectancy)}">${escapeHtml(formatMoney(summary.expectancy))}</strong>
      <span class="kpi-sub">Avg R: ${escapeHtml(formatR(summary.avgR))} (${summary.rSample} w/ risk)</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Profit Factor / Max DD</span>
      <strong class="kpi-val">${escapeHtml(formatPf(summary.pf))}</strong>
      <span class="kpi-sub">Max DD: <span class="loss">${escapeHtml(formatMoney(summary.maxDd))}</span></span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Open Exposure</span>
      <strong class="kpi-val">${summary.openCount}</strong>
      <span class="kpi-sub">Known max risk: ${escapeHtml(formatDollars(summary.openKnownRisk))}</span>
    </div>
  `;

  const series = computeEquitySeries(filtered);
  renderEquityChart(els.equityChart, series, { onSelectTrade: (id) => drawer.open(id) });

  const groups = groupByStrategy(filtered);
  if (!groups.length) {
    els.strategyRank.innerHTML = '<div class="empty-state">No closed trades to group by strategy.</div>';
  } else {
    const maxAbs = Math.max(...groups.map((g) => Math.abs(g.net)), 1);
    els.strategyRank.innerHTML = groups
      .map((g) => {
        const widthPct = Math.max((Math.abs(g.net) / maxAbs) * 48, 2).toFixed(1);
        const dir = g.net >= 0 ? "p" : "n";
        const active = state.filters.strategy === g.key ? "active" : "";
        return `
          <button type="button" class="rank-row ${active}" data-toggle-strategy="${escapeHtml(g.key)}">
            <span class="rank-name">${escapeHtml(strategyLabel(g.key))}<em>${g.n}</em></span>
            <span class="rank-bar"><i class="${dir}" style="width:${widthPct}%"></i></span>
            <span class="rank-val ${pnlClass(g.net)}">${escapeHtml(formatMoney(g.net))}</span>
          </button>
        `;
      })
      .join("");
    els.strategyRank.querySelectorAll("[data-toggle-strategy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.dataset.toggleStrategy;
        state.filters.strategy = state.filters.strategy === next ? "" : next;
        renderAll(true);
      });
    });
  }

  const recent = [...filtered]
    .filter((t) => TERMINAL_STATUSES.has(t.status))
    .sort((a, b) => String(b.closed_at || "").localeCompare(String(a.closed_at || "")))
    .slice(0, 8);
  if (!recent.length) {
    els.recentTrades.innerHTML = '<div class="empty-state">No closed trades match the current filters.</div>';
  } else {
    els.recentTrades.innerHTML = recent
      .map(
        (t) => `
          <button type="button" class="recent-row" data-open-trade="${escapeHtml(t.trade_id)}">
            <div class="recent-meta">
              <strong>${escapeHtml(t.symbol)} · ${escapeHtml(strategyLabel(t.strategy_type))}</strong>
              <small>${escapeHtml(closeLabel(t))} ${escapeHtml(formatShortDate(t.closed_at))} · ${t.hold_days ?? "—"}d hold · <span class="fee-badge ${escapeHtml(t.fee_match_status)}">${escapeHtml(feeStatusLabel(t.fee_match_status))}</span></small>
            </div>
            <div class="recent-pnl">
              <strong class="${pnlClass(t.gross_pnl)}">${escapeHtml(formatMoney(t.gross_pnl))}</strong>
              <small>${t.after_cost_pnl !== null && t.after_cost_pnl !== undefined ? `Net ${escapeHtml(formatMoney(t.after_cost_pnl))}` : escapeHtml(formatR(t.r_multiple))}</small>
            </div>
          </button>
        `
      )
      .join("");
    els.recentTrades.querySelectorAll("[data-open-trade]").forEach((btn) => {
      btn.addEventListener("click", () => drawer.open(btn.dataset.openTrade));
    });
  }
}

function renderExitsAndReturns(filtered) {
  const capHist = computeProfitCaptureHistogram(filtered);
  const exitBreakdown = computeExitBreakdown(filtered);
  const scatter = computeCaptureHoldScatter(filtered);
  const rHist = computeRMultipleHistogram(filtered);
  const capEff = computeCapitalEfficiency(filtered);
  const feeDrag = computeFeeDragSummary(filtered);

  const avgDaysText = capEff.avgHoldDays !== null ? `${capEff.avgHoldDays.toFixed(1)}d` : "—";
  const rorText = rHist.avgRorPct !== null ? `${rHist.avgRorPct >= 0 ? "+" : ""}${rHist.avgRorPct.toFixed(1)}%` : "—";

  els.exitsKpiGrid.innerHTML = `
    <div class="kpi">
      <span class="kpi-label">Avg Profit Capture</span>
      <strong class="kpi-val ${pnlClass(capHist.avgCapture)}">${escapeHtml(formatPct(capHist.avgCapture))}</strong>
      <span class="kpi-sub">Median ${escapeHtml(formatPct(capHist.medianCapture))} · ${capHist.sample}/${capHist.eligible} trades</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Avg R-Multiple / RoR</span>
      <strong class="kpi-val ${pnlClass(rHist.avgR)}">${escapeHtml(formatR(rHist.avgR))}</strong>
      <span class="kpi-sub">Avg RoR ${escapeHtml(rorText)} · ${rHist.sample}/${rHist.eligible} w/ risk</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Gross P/L per Day Held</span>
      <strong class="kpi-val ${pnlClass(capEff.avgPnlPerDay)}">${escapeHtml(formatMoney(capEff.avgPnlPerDay))}</strong>
      <span class="kpi-sub">Weighted ${escapeHtml(formatMoney(capEff.weightedPnlPerDay))}/d · Avg hold ${escapeHtml(avgDaysText)}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Verified Fee Drag</span>
      <strong class="kpi-val ${feeDrag.feeDragPctOfGrossProfit !== null ? "warn" : ""}">${escapeHtml(formatPct(feeDrag.feeDragPctOfGrossProfit))}</strong>
      <span class="kpi-sub">${escapeHtml(formatDollars(feeDrag.totalFees))} fees · ${feeDrag.verifiedCount}/${feeDrag.eligibleCount} verified</span>
    </div>
  `;

  els.captureHistSub.textContent = capHist.sample
    ? `Sample: ${capHist.sample}/${capHist.eligible} closed trades · Avg ${formatPct(capHist.avgCapture)} · Median ${formatPct(capHist.medianCapture)}`
    : "% of opening credit or max profit captured at close";
  renderHistogramChart(els.captureHist, {
    buckets: capHist.buckets,
    sample: capHist.sample,
    emptyMessage: "No closed trades with profit-capture data match the active filters.",
    ariaLabel: "Profit capture distribution histogram",
  });

  if (!exitBreakdown.totalRealised) {
    els.exitBreakdown.innerHTML = '<div class="empty-state">No closed trades with known P/L match the active filters.</div>';
  } else {
    els.exitBreakdown.innerHTML = `
      <table class="compact-table">
        <thead>
          <tr>
            <th>Outcome</th>
            <th class="num">Trades</th>
            <th class="num">Gross P/L</th>
            <th class="num">Avg Hold</th>
            <th class="num">Avg Capture</th>
          </tr>
        </thead>
        <tbody>
          ${exitBreakdown.rows
            .map(
              (r) => `
                <tr>
                  <td><span class="outcome-dot dot-${escapeHtml(r.key)}"></span><strong>${escapeHtml(r.label)}</strong></td>
                  <td class="num">${r.count} <small>(${escapeHtml(formatPct(r.share, 0))})</small></td>
                  <td class="num ${pnlClass(r.grossNet)}"><strong>${escapeHtml(formatMoney(r.grossNet))}</strong></td>
                  <td class="num">${r.avgHoldDays !== null ? `${r.avgHoldDays.toFixed(1)}d` : "—"}</td>
                  <td class="num ${pnlClass(r.avgCapture)}">${escapeHtml(formatPct(r.avgCapture))}</td>
                </tr>
              `
            )
            .join("")}
        </tbody>
      </table>
    `;
  }

  renderCaptureScatterChart(els.captureScatter, scatter, { onSelectTrade: (id) => drawer.open(id) });

  els.rmultHistSub.textContent = rHist.sample
    ? `Sample: ${rHist.sample}/${rHist.eligible} closed trades · Avg ${formatR(rHist.avgR)} (${rorText} RoR) · Median ${formatR(rHist.medianR)}`
    : "Gross P/L divided by defined max risk (1R = 100% RoR)";
  renderHistogramChart(els.rmultHist, {
    buckets: rHist.buckets,
    sample: rHist.sample,
    emptyMessage: "No closed trades with defined max risk match the active filters.",
    ariaLabel: "R-multiple and return on risk distribution histogram",
  });

  if (!capEff.byStrategy.length) {
    els.capitalEfficiency.innerHTML = '<div class="empty-state">No closed trades with hold-day data match the active filters.</div>';
  } else {
    els.capitalEfficiency.innerHTML = `
      <table class="compact-table clickable-rows">
        <thead>
          <tr>
            <th>Strategy</th>
            <th class="num">Trades</th>
            <th class="num">Avg Hold</th>
            <th class="num">Avg P/L / Day</th>
            <th class="num">Gross P/L</th>
          </tr>
        </thead>
        <tbody>
          ${capEff.byStrategy
            .map((s) => {
              const active = state.filters.strategy === s.key ? "active" : "";
              return `
                <tr class="${active}" data-toggle-strategy="${escapeHtml(s.key)}" tabindex="0">
                  <td><strong>${escapeHtml(strategyLabel(s.key))}</strong></td>
                  <td class="num">${s.n}</td>
                  <td class="num">${s.avgHoldDays.toFixed(1)}d</td>
                  <td class="num ${pnlClass(s.avgPnlPerDay)}"><strong>${escapeHtml(formatMoney(s.avgPnlPerDay))}/d</strong></td>
                  <td class="num ${pnlClass(s.grossNet)}">${escapeHtml(formatMoney(s.grossNet))}</td>
                </tr>
              `;
            })
            .join("")}
        </tbody>
      </table>
    `;
    els.capitalEfficiency.querySelectorAll("[data-toggle-strategy]").forEach((row) => {
      const toggle = () => {
        const next = row.dataset.toggleStrategy;
        state.filters.strategy = state.filters.strategy === next ? "" : next;
        renderAll(true);
      };
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          toggle();
        }
      });
    });
  }

  const covTier = feeDrag.coverageRatio === null
    ? ""
    : feeDrag.coverageRatio >= 0.9
      ? "good"
      : feeDrag.coverageRatio >= 0.5
        ? "partial"
        : "low";
  const covPct = feeDrag.coverageRatio !== null ? `${Math.round(feeDrag.coverageRatio * 100)}%` : "—";
  els.feeDragCoverage.innerHTML = `
    <span class="cov-pill ${covTier}"><i class="cov-dot"></i>Verified Match Coverage: <strong>${feeDrag.verifiedCount}/${feeDrag.eligibleCount}</strong> (${covPct})</span>
    ${feeDrag.incompleteCount ? `<span class="cov-pill partial"><i class="cov-dot"></i>Incomplete Fees: <strong>${feeDrag.incompleteCount}</strong></span>` : ""}
    ${feeDrag.unmatchedCount ? `<span class="cov-pill"><i class="cov-dot"></i>Unverified fees: <strong>${feeDrag.unmatchedCount}</strong></span>` : ""}
  `;

  if (!feeDrag.verifiedCount) {
    els.feeDragMetrics.innerHTML = '<div class="empty-state">No fee-verified closed trades match the active filters. After-cost metrics require verified opening and closing fills.</div>';
    els.feeFlippedBlock.innerHTML = "";
    return;
  }

  els.feeDragMetrics.innerHTML = `
    <div class="drawer-metric">
      <span>Verified Gross P/L</span>
      <strong class="${pnlClass(feeDrag.verifiedGrossNet)}">${escapeHtml(formatMoney(feeDrag.verifiedGrossNet))}</strong>
    </div>
    <div class="drawer-metric">
      <span>Total Verified Fees</span>
      <strong class="loss">-${escapeHtml(formatDollars(feeDrag.totalFees))}</strong>
    </div>
    <div class="drawer-metric">
      <span>Verified After-Cost P/L</span>
      <strong class="${pnlClass(feeDrag.verifiedAfterCostNet)}">${escapeHtml(formatMoney(feeDrag.verifiedAfterCostNet))}</strong>
    </div>
    <div class="drawer-metric">
      <span>Fees per Contract</span>
      <strong>${escapeHtml(formatDollars(feeDrag.feesPerContract))}</strong>
      <small>${feeDrag.totalContracts} contract${feeDrag.totalContracts === 1 ? "" : "s"}</small>
    </div>
    <div class="drawer-metric">
      <span>Fee Drag (% Gross Profit)</span>
      <strong class="warn">${escapeHtml(formatPct(feeDrag.feeDragPctOfGrossProfit))}</strong>
      <small>On ${escapeHtml(formatDollars(feeDrag.verifiedGrossWins))} gross winners</small>
    </div>
    <div class="drawer-metric">
      <span>Winners Flipped to Losers</span>
      <strong class="${feeDrag.flippedTrades.length ? "loss" : "profit"}">${feeDrag.flippedTrades.length}</strong>
      <small>Gross &gt; $0 → After-cost &lt; $0</small>
    </div>
  `;

  if (!feeDrag.flippedTrades.length) {
    els.feeFlippedBlock.innerHTML = `<p class="fee-flipped-none">No verified gross winners were flipped to after-cost losers in the current filter scope.</p>`;
  } else {
    els.feeFlippedBlock.innerHTML = `
      <h3 class="sub-head">Gross Winners Flipped to After-Cost Losers (${feeDrag.flippedTrades.length})</h3>
      <div class="recent-list">
        ${feeDrag.flippedTrades
          .map(
            (t) => `
              <button type="button" class="recent-row" data-open-trade="${escapeHtml(t.trade_id)}">
                <div class="recent-meta">
                  <strong>${escapeHtml(t.symbol)} · ${escapeHtml(strategyLabel(t.strategy_type))}</strong>
                  <small>Closed ${escapeHtml(formatShortDate(t.closed_at))} · Fees ${escapeHtml(formatDollars(t.fees_total))}</small>
                </div>
                <div class="recent-pnl">
                  <strong class="loss">${escapeHtml(formatMoney(t.after_cost_pnl))} net</strong>
                  <small>from <span class="profit">${escapeHtml(formatMoney(t.gross_pnl))}</span> gross</small>
                </div>
              </button>
            `
          )
          .join("")}
      </div>
    `;
    els.feeFlippedBlock.querySelectorAll("[data-open-trade]").forEach((btn) => {
      btn.addEventListener("click", () => drawer.open(btn.dataset.openTrade));
    });
  }
}

function formatCiRange(ciObj, fmtFn) {
  if (!ciObj || ciObj.lower === null || ciObj.upper === null) return "Insufficient sample (n < 5)";
  return `95% CI [${fmtFn(ciObj.lower)}, ${fmtFn(ciObj.upper)}]`;
}

function cellBgStyle(metric, value, scaleMax, thinLevel) {
  if (thinLevel === "empty" || value === null || value === undefined) return "";
  const tone = metricTone(metric, value);
  if (tone === "flat") return "";
  const intensity = metricIntensity(metric, value, scaleMax);
  const alpha =
    thinLevel === "ok"
      ? 0.08 + intensity * 0.26
      : thinLevel === "warn"
        ? 0.05 + intensity * 0.14
        : 0.03 + intensity * 0.08;
  const rgb = tone === "profit" ? "11, 122, 75" : "180, 35, 24";
  return `background-color: rgba(${rgb}, ${alpha.toFixed(3)});`;
}

function populatePivotControls() {
  const dimOptions = PIVOT_DIMENSIONS.map(
    (d) => `<option value="${escapeHtml(d.key)}">${escapeHtml(d.label)}</option>`
  ).join("");
  els.pivotRow.innerHTML = dimOptions;
  els.pivotCol.innerHTML = dimOptions;
  els.pivotMetric.innerHTML = PIVOT_METRICS.map(
    (m) => `<option value="${escapeHtml(m.key)}">${escapeHtml(m.label)}</option>`
  ).join("");
  els.pivotRow.value = state.explore.rowDim;
  els.pivotCol.value = state.explore.colDim;
  els.pivotMetric.value = state.explore.metric;
}

function renderExploreCellDetail(matrix) {
  const cellKey = state.explore.selectedCell;
  const cell = cellKey ? matrix.cells[cellKey] : null;
  if (!cell || !cell.n) {
    state.explore.selectedCell = null;
    els.pivotDetail.hidden = true;
    els.pivotDetail.innerHTML = "";
    return;
  }

  const ci = computeBootstrapCI(cell.trades);
  const filterInfo = cellGlobalFilterPatch(matrix.rowDim, cell.rowKey, matrix.colDim, cell.colKey);
  const sampleBadge =
    cell.thinLevel === "critical"
      ? `<span class="sample-badge critical">Thin sample (n = ${cell.n} &lt; 5)</span>`
      : cell.thinLevel === "warn"
        ? `<span class="sample-badge warn">Moderate sample (n = ${cell.n} &lt; 10)</span>`
        : `<span class="sample-badge ok">Solid sample (n = ${cell.n})</span>`;

  const applyBtnHtml = filterInfo.supported
    ? `<button type="button" class="btn-primary btn-sm" data-apply-cell-filter title="${escapeHtml(filterInfo.labels.join(" · "))}">Apply as global filter</button>`
    : `<span class="pivot-filter-unavail">Pivot-only dimensions (not in global filter bar)</span>`;

  els.pivotDetail.hidden = false;
  els.pivotDetail.innerHTML = `
    <div class="card-head">
      <div>
        <div class="pivot-detail-title-row">
          <h2>${escapeHtml(cell.rowLabel)} × ${escapeHtml(cell.colLabel)}</h2>
          ${sampleBadge}
        </div>
        <small>Click any trade below to open the Trade Detail Drawer</small>
      </div>
      <div class="pivot-detail-actions">
        ${applyBtnHtml}
        <button type="button" class="btn-clear" data-close-cell-detail>Close</button>
      </div>
    </div>

    <div class="fee-drag-metrics">
      <div class="drawer-metric">
        <span>Trades</span>
        <strong>${cell.n}</strong>
        <small>${cell.wins}W / ${cell.losses}L</small>
      </div>
      <div class="drawer-metric">
        <span>Gross P/L</span>
        <strong class="${pnlClass(cell.grossNet)}">${escapeHtml(formatMoney(cell.grossNet))}</strong>
        <small>Win rate ${escapeHtml(formatPct(cell.winRate))}</small>
      </div>
      <div class="drawer-metric">
        <span>Expectancy ($/trade)</span>
        <strong class="${pnlClass(cell.expectancy)}">${escapeHtml(formatMoney(cell.expectancy))}</strong>
        <small>${escapeHtml(ci.sufficient ? formatCiRange(ci.expectancy, formatMoney) : "Insufficient sample (n < 5)")}</small>
      </div>
      <div class="drawer-metric">
        <span>Profit Factor</span>
        <strong class="${metricTone("profit_factor", cell.profitFactor)}">${escapeHtml(formatPf(cell.profitFactor))}</strong>
        <small>${escapeHtml(ci.sufficient ? formatCiRange(ci.profitFactor, formatPf) : "Insufficient sample (n < 5)")}</small>
      </div>
      <div class="drawer-metric">
        <span>Avg R-Multiple</span>
        <strong class="${pnlClass(cell.avgR)}">${escapeHtml(formatR(cell.avgR))}</strong>
        <small>${cell.rSample}/${cell.n} with risk</small>
      </div>
      <div class="drawer-metric">
        <span>Bootstrap Method</span>
        <strong>${ci.sufficient ? `${Math.round(ci.confidence * 100)}% CI` : "n < 5"}</strong>
        <small>${ci.sufficient ? `${ci.iterations} seeded resamples` : "Need ≥ 5 realised trades"}</small>
      </div>
    </div>

    <div class="table-scroll pivot-detail-scroll">
      <table class="compact-table clickable-rows">
        <thead>
          <tr>
            <th>Closed</th>
            <th>Symbol</th>
            <th>Strategy</th>
            <th class="num">DTE</th>
            <th class="num">Hold</th>
            <th class="num">Gross P/L</th>
            <th class="num">R-Mult</th>
            <th class="num">Entry VIX</th>
          </tr>
        </thead>
        <tbody>
          ${cell.trades
            .map((t) => {
              const vixText =
                t.entry_vix_prior_close !== null && t.entry_vix_prior_close !== undefined
                  ? Number(t.entry_vix_prior_close).toFixed(1)
                  : "—";
              return `
                <tr data-open-trade="${escapeHtml(t.trade_id)}" tabindex="0">
                  <td>${escapeHtml(formatShortDate(t.closed_at))}</td>
                  <td><strong>${escapeHtml(t.symbol)}</strong></td>
                  <td>${escapeHtml(strategyLabel(t.strategy_type))}</td>
                  <td class="num">${t.dte_at_entry ?? "—"}</td>
                  <td class="num">${t.hold_days !== null && t.hold_days !== undefined ? `${t.hold_days}d` : "—"}</td>
                  <td class="num ${pnlClass(t.gross_pnl)}"><strong>${escapeHtml(formatMoney(t.gross_pnl))}</strong></td>
                  <td class="num ${pnlClass(t.r_multiple)}">${escapeHtml(formatR(t.r_multiple))}</td>
                  <td class="num">${escapeHtml(vixText)}</td>
                </tr>
              `;
            })
            .join("")}
        </tbody>
      </table>
    </div>
  `;

  const applyBtn = els.pivotDetail.querySelector("[data-apply-cell-filter]");
  if (applyBtn) {
    applyBtn.addEventListener("click", () => {
      Object.assign(state.filters, filterInfo.patch);
      state.explore.selectedCell = null;
      renderAll(true);
    });
  }
  els.pivotDetail.querySelector("[data-close-cell-detail]")?.addEventListener("click", () => {
    state.explore.selectedCell = null;
    renderExplore(applyFilters(state.allTrades, state.filters));
  });
  els.pivotDetail.querySelectorAll("tr[data-open-trade]").forEach((row) => {
    row.addEventListener("click", () => drawer.open(row.dataset.openTrade));
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        drawer.open(row.dataset.openTrade);
      }
    });
  });
}

function renderExplore(filtered) {
  const { rowDim, colDim, metric } = state.explore;
  els.pivotRow.value = rowDim;
  els.pivotCol.value = colDim;
  els.pivotMetric.value = metric;

  const matrix = buildPivotMatrix(filtered, { rowDim, colDim, metric });
  const globalCi = computeBootstrapCI(filtered);
  const solidCells = matrix.nonEmptyCellCount - matrix.thinCriticalCount - matrix.thinWarnCount;

  els.exploreKpiGrid.innerHTML = `
    <div class="kpi">
      <span class="kpi-label">Expectancy (Active Filter)</span>
      <strong class="kpi-val ${pnlClass(globalCi.expectancy.point)}">${escapeHtml(formatMoney(globalCi.expectancy.point))}</strong>
      <span class="kpi-sub">${escapeHtml(globalCi.sufficient ? formatCiRange(globalCi.expectancy, formatMoney) : "Insufficient sample (n < 5)")}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Profit Factor (Active Filter)</span>
      <strong class="kpi-val ${metricTone("profit_factor", globalCi.profitFactor.point)}">${escapeHtml(formatPf(globalCi.profitFactor.point))}</strong>
      <span class="kpi-sub">${escapeHtml(globalCi.sufficient ? formatCiRange(globalCi.profitFactor, formatPf) : "Insufficient sample (n < 5)")}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Realised Sample</span>
      <strong class="kpi-val">${matrix.grandTotal.n}</strong>
      <span class="kpi-sub">Gross ${escapeHtml(formatMoney(matrix.grandTotal.grossNet))} · Win rate ${escapeHtml(formatPct(matrix.grandTotal.winRate))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Matrix Sample Confidence</span>
      <strong class="kpi-val">${solidCells} / ${matrix.nonEmptyCellCount}</strong>
      <span class="kpi-sub">cells n ≥ 10 · ${matrix.thinWarnCount} thin (5–9) · ${matrix.thinCriticalCount} very thin (&lt;5)</span>
    </div>
  `;

  els.pivotNote.textContent = matrix.isMultiValued
    ? "Note: Multi-tag trades appear in each tag cell; row/column totals deduplicate by trade."
    : "";

  if (!matrix.rows.length || !matrix.cols.length) {
    els.pivotMatrix.innerHTML = '<div class="empty-state">No closed trades with known P/L match the active filters.</div>';
    state.explore.selectedCell = null;
    els.pivotDetail.hidden = true;
    els.pivotDetail.innerHTML = "";
    return;
  }

  const rowDimMeta = PIVOT_DIMENSIONS.find((d) => d.key === rowDim);
  const colDimMeta = PIVOT_DIMENSIONS.find((d) => d.key === colDim);

  const headerCells = matrix.cols
    .map((c) => `<th scope="col">${escapeHtml(c.label)}</th>`)
    .join("");

  const bodyRows = matrix.rows
    .map((r) => {
      const rowCells = matrix.cols
        .map((c) => {
          const cellKey = pivotCellKey(r.key, c.key);
          const cell = matrix.cells[cellKey];
          if (!cell || !cell.n) {
            return `<td class="pivot-cell empty"><span>—</span></td>`;
          }
          const isSelected = state.explore.selectedCell === cellKey;
          const valText = formatPivotMetric(metric, cell.metricValue);
          const tone = metricTone(metric, cell.metricValue);
          const bgStyle = cellBgStyle(metric, cell.metricValue, matrix.scaleMax, cell.thinLevel);
          return `
            <td class="pivot-cell-td">
              <button
                type="button"
                class="pivot-cell thin-${escapeHtml(cell.thinLevel)} ${isSelected ? "selected" : ""}"
                style="${bgStyle}"
                data-pivot-cell="${escapeHtml(cellKey)}"
                aria-pressed="${String(isSelected)}"
                title="${escapeHtml(`${r.label} × ${c.label}: ${valText} (n=${cell.n})`)}">
                <strong class="${tone}">${escapeHtml(valText)}</strong>
                <span class="pivot-n">n=${cell.n}</span>
              </button>
            </td>
          `;
        })
        .join("");

      const rt = matrix.rowTotals[r.key];
      const rtText = formatPivotMetric(metric, rt.metricValue);
      return `
        <tr>
          <th scope="row" class="pivot-row-head">${escapeHtml(r.label)}</th>
          ${rowCells}
          <td class="pivot-total-cell">
            <strong class="${metricTone(metric, rt.metricValue)}">${escapeHtml(rtText)}</strong>
            <span class="pivot-n">n=${rt.n}</span>
          </td>
        </tr>
      `;
    })
    .join("");

  const colTotalCells = matrix.cols
    .map((c) => {
      const ct = matrix.colTotals[c.key];
      return `
        <td class="pivot-total-cell">
          <strong class="${metricTone(metric, ct.metricValue)}">${escapeHtml(formatPivotMetric(metric, ct.metricValue))}</strong>
          <span class="pivot-n">n=${ct.n}</span>
        </td>
      `;
    })
    .join("");

  const gt = matrix.grandTotal;

  els.pivotMatrix.innerHTML = `
    <table class="pivot-table" aria-label="2D pivot heatmap">
      <thead>
        <tr>
          <th class="pivot-corner">${escapeHtml(rowDimMeta?.label || rowDim)} \\ ${escapeHtml(colDimMeta?.label || colDim)}</th>
          ${headerCells}
          <th scope="col" class="pivot-total-head">Total</th>
        </tr>
      </thead>
      <tbody>
        ${bodyRows}
      </tbody>
      <tfoot>
        <tr>
          <th scope="row" class="pivot-row-head pivot-total-head">Total</th>
          ${colTotalCells}
          <td class="pivot-total-cell pivot-grand-total">
            <strong class="${metricTone(metric, gt.metricValue)}">${escapeHtml(formatPivotMetric(metric, gt.metricValue))}</strong>
            <span class="pivot-n">n=${gt.n}</span>
          </td>
        </tr>
      </tfoot>
    </table>
  `;

  els.pivotMatrix.querySelectorAll("[data-pivot-cell]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.pivotCell;
      state.explore.selectedCell = state.explore.selectedCell === key ? null : key;
      renderExplore(applyFilters(state.allTrades, state.filters));
    });
  });

  renderExploreCellDetail(matrix);
}

function renderRiskAndAccount(filtered) {
  const snapshots = state.account?.snapshots || [];
  const rollComp = computeRollChainComparison(filtered);
  const rolling = computeRollingExpectancy(filtered);
  const sizing = computePostLossSizing(filtered, state.allTrades);
  const hourBreakdown = computeEntryHourBreakdown(filtered);
  const ddNlv = computeDrawdownAndNlvSeries(filtered, snapshots);
  const exposure = computeOpenExposureConcentration(filtered, ddNlv.latestNlv);

  const rollingKpiVal = rolling.sufficient ? formatMoney(rolling.latestExpectancy) : "—";
  const rollingKpiSub = rolling.sufficient
    ? `${rolling.windowSize}-trade WR ${formatPct(rolling.latestWinRate)}${rolling.isAdaptive ? " (adaptive window)" : ""}`
    : `${rolling.totalClosed} closed (need ≥ ${rolling.minTrades})`;

  const recoveryLabel = !ddNlv.realisedCount
    ? "—"
    : ddNlv.isRecovered
      ? "At High-Water Mark"
      : `${formatMoney(ddNlv.currentDd)}`;
  const recoverySub = !ddNlv.realisedCount
    ? "No closed trades in scope"
    : ddNlv.isRecovered
      ? `Longest DD: ${ddNlv.longestDdDays}d${ddNlv.reportingDate ? ` · as of ${ddNlv.reportingDate}` : ""}`
      : `In DD ${ddNlv.currentDdDays}d${ddNlv.reportingDate ? ` as of ${ddNlv.reportingDate}` : ""} (longest ${ddNlv.longestDdDays}d)`;

  const openRiskSub = exposure.totalRiskPctNlv !== null
    ? `${exposure.openCount} open · ${formatPct(exposure.totalRiskPctNlv)} of NLV (${formatDollars(exposure.latestNlv)})`
    : `${exposure.openCount} open · ${exposure.knownRiskCount} with defined risk`;

  els.riskKpiGrid.innerHTML = `
    <div class="kpi">
      <span class="kpi-label">Max Drawdown / Duration</span>
      <strong class="kpi-val ${ddNlv.maxDd < 0 ? "loss" : ""}">${escapeHtml(formatMoney(ddNlv.maxDd))}</strong>
      <span class="kpi-sub">Longest DD: ${ddNlv.longestDdDays}d${ddNlv.maxDdDate ? ` · Trough ${escapeHtml(ddNlv.maxDdDate)}` : ""}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Drawdown Recovery Status</span>
      <strong class="kpi-val ${ddNlv.isRecovered ? "profit" : "loss"}">${escapeHtml(recoveryLabel)}</strong>
      <span class="kpi-sub">${escapeHtml(recoverySub)}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Latest Rolling Expectancy</span>
      <strong class="kpi-val ${pnlClass(rolling.latestExpectancy)}">${escapeHtml(rollingKpiVal)}</strong>
      <span class="kpi-sub">${escapeHtml(rollingKpiSub)}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Open Known Max Risk</span>
      <strong class="kpi-val">${escapeHtml(formatDollars(exposure.totalKnownRisk))}</strong>
      <span class="kpi-sub">${escapeHtml(openRiskSub)}</span>
    </div>
  `;

  // 1. Rolling Expectancy & Win Rate
  if (rolling.sufficient) {
    els.rollingSub.textContent = rolling.isAdaptive
      ? `Adaptive ${rolling.windowSize}-trade rolling window (${rolling.totalClosed} closed trades < ${rolling.targetWindow} default) · click any point to open the Trade Detail Drawer`
      : `${rolling.windowSize}-trade rolling window across ${rolling.totalClosed} closed trades · click any point to open the Trade Detail Drawer`;
  } else {
    els.rollingSub.textContent = `Default ${rolling.targetWindow}-trade window (adaptive down to ${rolling.minTrades} trades) · currently ${rolling.totalClosed} closed trades`;
  }
  renderRollingExpectancyChart(els.rollingChart, rolling, { onSelectTrade: (id) => drawer.open(id) });

  // 2. Roll-Chain Anatomy
  if (!rollComp.totalRealised) {
    els.rollComparison.innerHTML = '<div class="empty-state">No closed trades with known P/L match the active filters.</div>';
    els.rolledTradesList.innerHTML = "";
  } else {
    const groups = [
      { label: "Rolled / Adjusted", data: rollComp.rolled },
      { label: "Non-Rolled (Took the Loss)", data: rollComp.nonRolledLosses },
      { label: "Non-Rolled (All)", data: rollComp.nonRolled },
    ];
    const formatAdjPnlCell = (data) => {
      if (data.totalAdjustmentPnl !== null) {
        const covText = data.totalRollEvents > 0
          ? `${data.knownAdjustmentEventCount}/${data.totalRollEvents} known`
          : `${data.knownAdjustmentEventCount} known`;
        const avgText = data.avgPnlPerAdjustment !== null
          ? ` · ${formatMoney(data.avgPnlPerAdjustment)}/adj`
          : "";
        return `<strong>${escapeHtml(formatMoney(data.totalAdjustmentPnl))}</strong><div><small>${escapeHtml(covText + avgText)}</small></div>`;
      }
      if (data.totalRollEvents > 0) {
        return `—<div><small>0/${data.totalRollEvents} known</small></div>`;
      }
      return "—";
    };
    els.rollComparison.innerHTML = `
      <table class="compact-table">
        <thead>
          <tr>
            <th>Group</th>
            <th class="num">Trades (n)</th>
            <th class="num">Gross P/L</th>
            <th class="num">Win Rate</th>
            <th class="num">Avg P/L</th>
            <th class="num">Avg Hold</th>
            <th class="num">Adj. Events</th>
            <th class="num">Adj. Event P/L</th>
          </tr>
        </thead>
        <tbody>
          ${groups
            .map(
              ({ label, data }) => `
                <tr>
                  <td><strong>${escapeHtml(label)}</strong></td>
                  <td class="num">${data.count} <small>(${data.wins}W / ${data.losses}L)</small></td>
                  <td class="num ${pnlClass(data.grossNet)}"><strong>${escapeHtml(formatMoney(data.grossNet))}</strong></td>
                  <td class="num">${escapeHtml(formatPct(data.winRate))}</td>
                  <td class="num ${pnlClass(data.avgPnl)}">${escapeHtml(formatMoney(data.avgPnl))}</td>
                  <td class="num">${data.avgHoldDays !== null ? `${data.avgHoldDays.toFixed(1)}d` : "—"}</td>
                  <td class="num">${data.totalRollEvents}</td>
                  <td class="num ${pnlClass(data.totalAdjustmentPnl)}">${formatAdjPnlCell(data)}</td>
                </tr>
              `
            )
            .join("")}
        </tbody>
      </table>
    `;

    if (!rollComp.rolledTrades.length) {
      els.rolledTradesList.innerHTML = '<p class="fee-flipped-none">No rolled or adjusted closed trades in the current filter scope.</p>';
    } else {
      els.rolledTradesList.innerHTML = `
        <h3 class="sub-head">Rolled / Adjusted Closed Trades (${rollComp.rolledTrades.length}) — click to inspect timeline</h3>
        <div class="recent-list">
          ${rollComp.rolledTrades
            .map((t) => {
              const adjSub = t.adjustment_pnl !== null
                ? `Adj P/L ${formatMoney(t.adjustment_pnl)}${t.roll_count > 0 && t.adjustment_pnl_known_count < t.roll_count ? ` (${t.adjustment_pnl_known_count}/${t.roll_count} known)` : ""}`
                : t.roll_count > 0
                  ? `Adj P/L unknown (0/${t.roll_count})`
                  : t.status;
              return `
                <button type="button" class="recent-row" data-open-trade="${escapeHtml(t.trade_id)}">
                  <div class="recent-meta">
                    <strong>${escapeHtml(t.symbol)} · ${escapeHtml(strategyLabel(t.strategy_type))}</strong>
                    <small>Closed ${escapeHtml(formatShortDate(t.closed_at))} · ${t.roll_count} roll/adjust event${t.roll_count === 1 ? "" : "s"}${t.hold_days !== null ? ` · ${t.hold_days}d hold` : ""}</small>
                  </div>
                  <div class="recent-pnl">
                    <strong class="${pnlClass(t.gross_pnl)}">${escapeHtml(formatMoney(t.gross_pnl))}</strong>
                    <small>${escapeHtml(adjSub)}</small>
                  </div>
                </button>
              `;
            })
            .join("")}
        </div>
      `;
      els.rolledTradesList.querySelectorAll("[data-open-trade]").forEach((btn) => {
        btn.addEventListener("click", () => drawer.open(btn.dataset.openTrade));
      });
    }
  }

  // 3. Behavioral Checks: Post-Loss Sizing
  if (!sizing.totalPaired) {
    els.postLossSizing.innerHTML = '<div class="empty-state">Need sequential trades with defined max risk opened after prior closes to compare post-loss vs post-win sizing.</div>';
  } else {
    const deltaLabel = sizing.deltaRisk !== null
      ? `${sizing.deltaRisk >= 0 ? "+" : "-"}${formatDollars(Math.abs(sizing.deltaRisk))}`
      : "—";
    const ratioLabel = sizing.ratio !== null ? `${sizing.ratio.toFixed(2)}× vs after-win` : "Need both samples";
    els.postLossSizing.innerHTML = `
      <div class="sizing-grid">
        <div class="drawer-metric">
          <span>After a Loss</span>
          <strong>${escapeHtml(formatDollars(sizing.afterLoss.avgRisk))}</strong>
          <small>n=${sizing.afterLoss.n}${sizing.afterLoss.medianRisk !== null ? ` · Med ${escapeHtml(formatDollars(sizing.afterLoss.medianRisk))}` : ""}</small>
        </div>
        <div class="drawer-metric">
          <span>After a Win</span>
          <strong>${escapeHtml(formatDollars(sizing.afterWin.avgRisk))}</strong>
          <small>n=${sizing.afterWin.n}${sizing.afterWin.medianRisk !== null ? ` · Med ${escapeHtml(formatDollars(sizing.afterWin.medianRisk))}` : ""}</small>
        </div>
        <div class="drawer-metric">
          <span>Sizing Delta (Loss − Win)</span>
          <strong class="${sizing.deltaRisk !== null && sizing.deltaRisk > 0 ? "warn" : ""}">${escapeHtml(deltaLabel)}</strong>
          <small>${escapeHtml(ratioLabel)}</small>
        </div>
      </div>
      <p class="sizing-note">Pairs filtered entries against the most recent prior realised close across the full account (${sizing.totalPaired} paired entries). Observational check for tilt or size reduction.</p>
    `;
  }

  // 4. Behavioral Checks: Entry Hour (UTC)
  els.entryHourSub.textContent = hourBreakdown.sample
    ? `${hourBreakdown.sample}/${hourBreakdown.eligible} closed trades with entry timestamp${hourBreakdown.unknownCount ? ` (${hourBreakdown.unknownCount} date-only)` : ""}`
    : "Gross P/L and win rate by opening fill / entry timestamp hour (UTC)";

  if (!hourBreakdown.hours.length) {
    els.entryHourBreakdown.innerHTML = '<div class="empty-state">No closed trades with UTC entry timestamps match the active filters.</div>';
  } else {
    els.entryHourBreakdown.innerHTML = `
      <table class="compact-table">
        <thead>
          <tr>
            <th>Hour (UTC)</th>
            <th class="num">Trades</th>
            <th class="num">Win Rate</th>
            <th class="num">Avg P/L</th>
            <th class="num">Gross P/L</th>
          </tr>
        </thead>
        <tbody>
          ${hourBreakdown.hours
            .map(
              (h) => `
                <tr>
                  <td><strong>${escapeHtml(h.label)}</strong></td>
                  <td class="num">${h.n}</td>
                  <td class="num">${escapeHtml(formatPct(h.winRate, 0))}</td>
                  <td class="num ${pnlClass(h.avgPnl)}">${escapeHtml(formatMoney(h.avgPnl))}</td>
                  <td class="num ${pnlClass(h.grossNet)}"><strong>${escapeHtml(formatMoney(h.grossNet))}</strong></td>
                </tr>
              `
            )
            .join("")}
        </tbody>
      </table>
    `;
  }

  // 5. Account NLV vs Realised P/L & Drawdown Recovery
  els.nlvSub.textContent = ddNlv.hasNlv
    ? `${ddNlv.nlvPoints.length} NLV snapshot${ddNlv.nlvPoints.length === 1 ? "" : "s"} (includes cashflows/deposits/withdrawals) vs ${ddNlv.realisedCount} realised trades`
    : "No account NLV snapshots available for this scope (plotting cumulative realised gross P/L only)";
  renderNlvVsPnlChart(els.nlvChart, ddNlv);

  els.ddRecoveryMetrics.innerHTML = `
    <div class="drawer-metric">
      <span>Max Drawdown ($)</span>
      <strong class="${ddNlv.maxDd < 0 ? "loss" : ""}">${escapeHtml(formatMoney(ddNlv.maxDd))}</strong>
      <small>${ddNlv.maxDdDate ? `Trough on ${escapeHtml(ddNlv.maxDdDate)}` : "No drawdown observed"}</small>
    </div>
    <div class="drawer-metric">
      <span>Longest DD Duration</span>
      <strong>${ddNlv.longestDdDays}d</strong>
      <small>Calendar days peak-to-recovery/trough</small>
    </div>
    <div class="drawer-metric">
      <span>Current Status</span>
      <strong class="${ddNlv.isRecovered ? "profit" : "loss"}">${escapeHtml(recoveryLabel)}</strong>
      <small>${escapeHtml(recoverySub)}</small>
    </div>
    <div class="drawer-metric">
      <span>Latest Account NLV</span>
      <strong>${ddNlv.latestNlv !== null ? escapeHtml(formatDollars(ddNlv.latestNlv)) : "—"}</strong>
      <small>${ddNlv.latestNlvDate ? `As of ${escapeHtml(ddNlv.latestNlvDate)}${ddNlv.nlvDelta !== null ? ` · Δ ${escapeHtml(formatMoney(ddNlv.nlvDelta))}` : ""}` : "No NLV snapshot"}</small>
    </div>
  `;

  // 6. Open Exposure Concentration
  if (!exposure.openCount) {
    els.exposureSub.textContent = "No open/active trades match the active filters.";
    els.exposureGroups.innerHTML = '<div class="empty-state" style="grid-column:1 / -1">No open trades in the current filter scope.</div>';
    els.openTradesTable.innerHTML = "";
    return;
  }

  els.exposureSub.textContent = `${exposure.openCount} open trade${exposure.openCount === 1 ? "" : "s"} · Known max risk ${formatDollars(exposure.totalKnownRisk)}${exposure.totalRiskPctNlv !== null ? ` (${formatPct(exposure.totalRiskPctNlv)} of latest NLV)` : ""}${exposure.unknownRiskCount ? ` · ${exposure.unknownRiskCount} without defined risk` : ""}`;

  const renderGroupBox = (title, items) => {
    const rowsHtml = items
      .map((item) => {
        const barW = Math.round(item.shareOfOpenRisk * 100);
        const nlvText = item.pctOfNlv !== null ? ` · ${formatPct(item.pctOfNlv)} NLV` : "";
        return `
          <tr>
            <td>
              <strong>${escapeHtml(item.label)}</strong> <small>(${item.count})</small>
              <span class="exposure-bar-track"><i class="exposure-bar-fill" style="width:${barW}%"></i></span>
            </td>
            <td class="num">
              <strong>${escapeHtml(formatDollars(item.knownRisk))}</strong>
              <div><small>${escapeHtml(formatPct(item.shareOfOpenRisk, 0))}${escapeHtml(nlvText)}</small></div>
            </td>
          </tr>
        `;
      })
      .join("");
    return `
      <div class="exposure-box">
        <h3>${escapeHtml(title)}</h3>
        <table class="compact-table">
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    `;
  };

  els.exposureGroups.innerHTML = [
    renderGroupBox("By Underlying Symbol", exposure.bySymbol),
    renderGroupBox("By Expiration Week", exposure.byExpiryWeek),
    renderGroupBox("By Directional Bias", exposure.byDirectionalBias),
  ].join("");

  els.openTradesTable.innerHTML = `
    <h3 class="sub-head">Open Trades (${exposure.openTrades.length}) — click any row to open the Trade Detail Drawer</h3>
    <div class="table-scroll">
      <table class="compact-table clickable-rows">
        <thead>
          <tr>
            <th>Symbol</th>
            <th>Strategy</th>
            <th>Bias</th>
            <th>Expiration</th>
            <th>Expiry Week</th>
            <th class="num">Known Max Risk</th>
            <th class="num">% of NLV</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          ${exposure.openTrades
            .map(
              (t) => `
                <tr data-open-trade="${escapeHtml(t.trade_id)}" tabindex="0">
                  <td><strong>${escapeHtml(t.symbol)}</strong></td>
                  <td>${escapeHtml(strategyLabel(t.strategy_type))}</td>
                  <td><span class="bias-pill ${escapeHtml(t.directional_bias)}">${escapeHtml(biasLabel(t.directional_bias))}</span></td>
                  <td>${escapeHtml(t.expiration || "—")}</td>
                  <td>${escapeHtml(t.expiryWeek)}</td>
                  <td class="num"><strong>${t.max_risk !== null ? escapeHtml(formatDollars(t.max_risk)) : "—"}</strong></td>
                  <td class="num">${t.pctOfNlv !== null ? escapeHtml(formatPct(t.pctOfNlv)) : "—"}</td>
                  <td><span class="status-pill open">${escapeHtml(t.status)}</span></td>
                </tr>
              `
            )
            .join("")}
        </tbody>
      </table>
    </div>
  `;

  els.openTradesTable.querySelectorAll("tr[data-open-trade]").forEach((row) => {
    row.addEventListener("click", () => drawer.open(row.dataset.openTrade));
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        drawer.open(row.dataset.openTrade);
      }
    });
  });
}

function populateSimulatorDims() {
  els.simDim.innerHTML = SIMULATOR_DIMENSIONS.map(
    (d) => `<option value="${escapeHtml(d.key)}">${escapeHtml(d.label)}</option>`
  ).join("");
  els.simDim.value = state.simulate.dim;
}

function populateSimulatorValues(filtered) {
  const options = discoverRuleOptions(filtered, state.simulate.dim);
  const prevVal = els.simVal.value;
  if (!options.length) {
    els.simVal.innerHTML = '<option value="">No values in scope</option>';
    els.simVal.disabled = true;
    els.simAdd.disabled = true;
    return;
  }
  els.simVal.disabled = false;
  els.simAdd.disabled = false;
  els.simVal.innerHTML = options
    .map(
      (opt) =>
        `<option value="${escapeHtml(opt.key)}" data-label="${escapeHtml(opt.label)}">${escapeHtml(opt.label)} (${opt.count})</option>`
    )
    .join("");
  if (options.some((o) => o.key === prevVal)) {
    els.simVal.value = prevVal;
  }
}

function formatDeltaPts(diffRatio) {
  if (diffRatio === null || diffRatio === undefined || Number.isNaN(diffRatio)) return "—";
  const pts = diffRatio * 100;
  return `${pts >= 0 ? "+" : ""}${pts.toFixed(1)} pts`;
}

function formatDeltaPf(diff) {
  if (diff === null || diff === undefined || Number.isNaN(diff)) return "—";
  return `${diff >= 0 ? "+" : ""}${diff.toFixed(2)}`;
}

function renderSimulator(filtered) {
  populateSimulatorValues(filtered);
  const sim = simulateExclusionRules(filtered, state.simulate.rules);
  const actual = sim.actualSummary;
  const simulated = sim.simulatedSummary;

  els.simClear.hidden = state.simulate.rules.length === 0;
  if (!state.simulate.rules.length) {
    els.simRules.innerHTML = '<span class="sim-rules-empty">No exclusion rules active. Choose a dimension and value above to simulate skipping matching trades.</span>';
  } else {
    els.simRules.innerHTML = state.simulate.rules
      .map((rule) => {
        const count = sim.ruleMatchCounts[rule.id] ?? 0;
        return `
          <span class="sim-rule-chip ${rule.enabled ? "" : "disabled"}" data-rule-id="${escapeHtml(rule.id)}">
            <label>
              <input type="checkbox" data-toggle-rule="${escapeHtml(rule.id)}" ${rule.enabled ? "checked" : ""}>
              <span>Exclude ${escapeHtml(ruleLabel(rule))}</span>
            </label>
            <span class="sim-rule-count" title="Matching closed trades in scope">${count}</span>
            <button type="button" class="sim-rule-remove" data-remove-rule="${escapeHtml(rule.id)}" aria-label="Remove rule">✕</button>
          </span>
        `;
      })
      .join("");

    els.simRules.querySelectorAll("[data-toggle-rule]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const rule = state.simulate.rules.find((r) => r.id === cb.dataset.toggleRule);
        if (rule) {
          rule.enabled = cb.checked;
          renderSimulator(applyFilters(state.allTrades, state.filters));
        }
      });
    });
    els.simRules.querySelectorAll("[data-remove-rule]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.simulate.rules = state.simulate.rules.filter((r) => r.id !== btn.dataset.removeRule);
        renderSimulator(applyFilters(state.allTrades, state.filters));
      });
    });
  }

  const pfDelta = sim.deltas.pf;
  const ddDelta = sim.deltas.maxDd;
  const ddDeltaTone = ddDelta > 0 ? "profit" : ddDelta < 0 ? "loss" : "flat";
  const ddDeltaLabel = ddDelta === 0 ? "$0" : ddDelta > 0 ? `+${formatDollars(ddDelta)} shallower` : `-${formatDollars(Math.abs(ddDelta))} deeper`;

  els.simKpis.innerHTML = `
    <div class="kpi">
      <span class="kpi-label">Trades Kept / Excluded</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val">${sim.keptCount} / ${sim.totalRealised}</strong>
        <span class="sim-delta-badge ${sim.excludedCount ? "loss" : "flat"}">${sim.excludedCount} excl.</span>
      </div>
      <span class="kpi-sub">Actual: ${actual.knownPnlCount} closed w/ P/L</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Simulated Gross P/L</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val ${pnlClass(simulated.grossNet)}">${escapeHtml(formatMoney(simulated.grossNet))}</strong>
        <span class="sim-delta-badge ${pnlClass(sim.deltas.grossNet)}">${escapeHtml(formatMoney(sim.deltas.grossNet))}</span>
      </div>
      <span class="kpi-sub">Actual: ${escapeHtml(formatMoney(actual.grossNet))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Simulated Win Rate</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val">${escapeHtml(formatPct(simulated.winRate))}</strong>
        <span class="sim-delta-badge ${pnlClass(sim.deltas.winRate)}">${escapeHtml(formatDeltaPts(sim.deltas.winRate))}</span>
      </div>
      <span class="kpi-sub">Actual: ${escapeHtml(formatPct(actual.winRate))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Simulated Expectancy</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val ${pnlClass(simulated.expectancy)}">${escapeHtml(formatMoney(simulated.expectancy))}</strong>
        <span class="sim-delta-badge ${pnlClass(sim.deltas.expectancy)}">${escapeHtml(formatMoney(sim.deltas.expectancy))}</span>
      </div>
      <span class="kpi-sub">Actual: ${escapeHtml(formatMoney(actual.expectancy))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Simulated Profit Factor</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val">${escapeHtml(formatPf(simulated.pf))}</strong>
        <span class="sim-delta-badge ${pnlClass(pfDelta)}">${escapeHtml(formatDeltaPf(pfDelta))}</span>
      </div>
      <span class="kpi-sub">Actual: ${escapeHtml(formatPf(actual.pf))}</span>
    </div>
    <div class="kpi">
      <span class="kpi-label">Simulated Max Drawdown</span>
      <div class="sim-kpi-pair">
        <strong class="kpi-val ${simulated.maxDd < 0 ? "loss" : ""}">${escapeHtml(formatMoney(simulated.maxDd))}</strong>
        <span class="sim-delta-badge ${ddDeltaTone}">${escapeHtml(ddDeltaLabel)}</span>
      </div>
      <span class="kpi-sub">Actual: ${escapeHtml(formatMoney(actual.maxDd))}</span>
    </div>
  `;

  els.simChartSub.textContent = sim.activeRuleCount
    ? `${sim.activeRuleCount} active rule${sim.activeRuleCount === 1 ? "" : "s"} excluding ${sim.excludedCount} of ${sim.totalRealised} closed trades · click any point to inspect trade`
    : "Dashed slate = actual closed trades · solid green = simulated after active exclusion rules · click any point to inspect trade";
  renderSimulatedEquityChart(els.simChart, sim.equityComparison, { onSelectTrade: (id) => drawer.open(id) });

  els.simExcludedTitle.textContent = `Excluded Trades (${sim.excludedCount})`;
  if (!sim.excludedTrades.length) {
    els.simExcludedList.innerHTML = '<div class="empty-state">No trades are currently excluded. Add or enable an exclusion rule above to inspect excluded trades.</div>';
    return;
  }

  els.simExcludedList.innerHTML = `
    <div class="table-scroll">
      <table class="compact-table clickable-rows">
        <thead>
          <tr>
            <th>Closed</th>
            <th>Symbol</th>
            <th>Strategy</th>
            <th class="num">DTE</th>
            <th class="num">Hold</th>
            <th class="num">Entry VIX</th>
            <th>Matched Rule(s)</th>
            <th class="num">Gross P/L</th>
          </tr>
        </thead>
        <tbody>
          ${sim.excludedTrades
            .map(({ trade: t, matchedRules }) => {
              const vixText =
                t.entry_vix_prior_close !== null && t.entry_vix_prior_close !== undefined
                  ? Number(t.entry_vix_prior_close).toFixed(1)
                  : "—";
              return `
                <tr data-open-trade="${escapeHtml(t.trade_id)}" tabindex="0">
                  <td>${escapeHtml(formatShortDate(t.closed_at))}</td>
                  <td><strong>${escapeHtml(t.symbol)}</strong></td>
                  <td>${escapeHtml(strategyLabel(t.strategy_type))}</td>
                  <td class="num">${t.dte_at_entry ?? "—"}</td>
                  <td class="num">${t.hold_days !== null && t.hold_days !== undefined ? `${t.hold_days}d` : "—"}</td>
                  <td class="num">${escapeHtml(vixText)}</td>
                  <td>${escapeHtml(matchedRules.join("; "))}</td>
                  <td class="num ${pnlClass(t.gross_pnl)}"><strong>${escapeHtml(formatMoney(t.gross_pnl))}</strong></td>
                </tr>
              `;
            })
            .join("")}
        </tbody>
      </table>
    </div>
  `;

  els.simExcludedList.querySelectorAll("tr[data-open-trade]").forEach((row) => {
    row.addEventListener("click", () => drawer.open(row.dataset.openTrade));
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        drawer.open(row.dataset.openTrade);
      }
    });
  });
}

function renderReports() {
  // Apply dimension/status/search filters across all years so multi-year YoY & Close-Month selectors stay functional
  const reportTrades = applyFilters(state.allTrades, { ...state.filters, period: "all" });
  const allYears = discoverTradeYears(reportTrades);
  const closedYears = discoverClosedYears(reportTrades);
  const fallbackYear = new Date().getUTCFullYear();
  const selectableYears = allYears.length ? allYears : [fallbackYear];

  if (!state.reports.closeMonthYear || !selectableYears.includes(Number(state.reports.closeMonthYear))) {
    state.reports.closeMonthYear = closedYears.length ? closedYears[0] : selectableYears[0];
  }

  els.closeMonthYear.innerHTML = selectableYears
    .map((yr) => `<option value="${yr}">${yr}</option>`)
    .join("");
  els.closeMonthYear.value = String(state.reports.closeMonthYear);

  const grid = computeCloseMonthGrid(reportTrades, state.reports.closeMonthYear);
  const periodHint = state.filters.period !== "all" ? ` · Ignoring top period "${state.filters.period}" for full-year view` : "";
  els.closeMonthSub.textContent = `${grid.year}: ${grid.yearClosedCount} closed · ${grid.yearOpenedCount} opened · YTD Gross ${formatMoney(grid.yearGrossNet)} · Click any month to open Calendar${periodHint}`;

  els.closeMonthGrid.innerHTML = grid.months
    .map((m) => {
      const isEmpty = m.closedCount === 0 && m.openedCount === 0;
      return `
        <button type="button" class="month-card ${isEmpty ? "empty-month" : ""}" data-open-month="${escapeHtml(m.monthKey)}" title="Open ${escapeHtml(m.label)} in Calendar">
          <div class="month-card-head">
            <span>${escapeHtml(m.shortLabel)} ${grid.year}</span>
            <small>YTD ${escapeHtml(formatMoney(m.ytdCum))}</small>
          </div>
          <strong class="month-card-pnl ${m.knownPnlCount ? pnlClass(m.grossNet) : "flat"}">${m.knownPnlCount ? escapeHtml(formatMoney(m.grossNet)) : "—"}</strong>
          <div class="month-card-meta">
            <span>Closed ${m.closedCount}</span>
            <span>Opened ${m.openedCount}</span>
          </div>
        </button>
      `;
    })
    .join("");

  els.closeMonthGrid.querySelectorAll("[data-open-month]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const monthKey = btn.dataset.openMonth;
      const [y, m] = monthKey.split("-").map(Number);
      state.calMonth = { year: y, month: m };
      state.filters.month = monthKey;
      if (state.filters.period !== "all" && state.filters.period !== `y${y}`) {
        state.filters.period = "all";
      }
      state.filters.tab = "calendar";
      renderAll(true);
    });
  });

  // Year-over-Year Comparison & P&L Bridge
  if (closedYears.length < 2) {
    els.yoyControls.hidden = true;
    els.yoySub.textContent = "Need at least 2 calendar years with closed trades (known P/L) in the active filters to compute a YoY P&L bridge.";
    els.yoyBody.innerHTML = `<div class="empty-state">Only ${closedYears.length} year${closedYears.length === 1 ? "" : "s"} of closed trades with known P/L available under the active filters.</div>`;
    return;
  }

  els.yoyControls.hidden = false;
  if (!state.reports.yoyCurr || !closedYears.includes(Number(state.reports.yoyCurr))) {
    state.reports.yoyCurr = closedYears[0];
  }
  if (!state.reports.yoyBase || !closedYears.includes(Number(state.reports.yoyBase)) || Number(state.reports.yoyBase) === Number(state.reports.yoyCurr)) {
    state.reports.yoyBase = closedYears.find((y) => y !== Number(state.reports.yoyCurr)) ?? closedYears[1];
  }

  const yearOptsHtml = closedYears.map((yr) => `<option value="${yr}">${yr}</option>`).join("");
  els.yoyBase.innerHTML = yearOptsHtml;
  els.yoyCurr.innerHTML = yearOptsHtml;
  els.yoyBase.value = String(state.reports.yoyBase);
  els.yoyCurr.value = String(state.reports.yoyCurr);

  const baseSum = computeYearSummary(reportTrades, state.reports.yoyBase);
  const currSum = computeYearSummary(reportTrades, state.reports.yoyCurr);
  const bridge = computeYoyBridge(baseSum, currSum);

  els.yoySub.textContent = `Comparing ${currSum.year} vs ${baseSum.year} baseline · Exact algebraic decomposition into Volume, Win Rate, Avg Win, and Avg Loss`;

  const wrDelta = currSum.winRate !== null && baseSum.winRate !== null ? currSum.winRate - baseSum.winRate : null;
  const avgDelta = currSum.avg !== null && baseSum.avg !== null ? currSum.avg - baseSum.avg : null;
  const awDelta = currSum.aw !== null && baseSum.aw !== null ? currSum.aw - baseSum.aw : null;
  const alDelta = currSum.al !== null && baseSum.al !== null ? currSum.al - baseSum.al : null;
  const pfDelta =
    currSum.pf !== null && baseSum.pf !== null && Number.isFinite(currSum.pf) && Number.isFinite(baseSum.pf)
      ? currSum.pf - baseSum.pf
      : null;
  const ddDelta = Number((currSum.maxDd - baseSum.maxDd).toFixed(2));

  const maxStep = bridge
    ? Math.max(
        Math.abs(bridge.volume),
        Math.abs(bridge.winRate),
        Math.abs(bridge.avgWin),
        Math.abs(bridge.avgLoss),
        Math.abs(bridge.delta),
        1
      )
    : 1;

  const bridgeStepRow = (label, value, isTotal = false) => {
    const pct = Math.min((Math.abs(value) / maxStep) * 48, 48).toFixed(1);
    const barClass = value >= 0 ? "pos" : "neg";
    return `
      <div class="bridge-row ${isTotal ? "total" : ""}">
        <span>${escapeHtml(label)}</span>
        <span class="bridge-track"><i class="bridge-bar ${barClass}" style="width:${pct}%"></i></span>
        <span class="bridge-val ${pnlClass(value)}">${escapeHtml(formatMoney(value))}</span>
      </div>
    `;
  };

  els.yoyBody.innerHTML = `
    <div class="yoy-layout">
      <div class="table-scroll">
        <table class="compact-table">
          <thead>
            <tr>
              <th>Metric</th>
              <th class="num">${baseSum.year} (Base)</th>
              <th class="num">${currSum.year} (Compare)</th>
              <th class="num">Delta</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Closed Trades (w/ P/L)</strong></td>
              <td class="num">${baseSum.n}</td>
              <td class="num">${currSum.n}</td>
              <td class="num">${currSum.n - baseSum.n >= 0 ? "+" : ""}${currSum.n - baseSum.n}</td>
            </tr>
            <tr>
              <td><strong>Gross Realised P/L</strong></td>
              <td class="num ${pnlClass(baseSum.net)}">${escapeHtml(formatMoney(baseSum.net))}</td>
              <td class="num ${pnlClass(currSum.net)}"><strong>${escapeHtml(formatMoney(currSum.net))}</strong></td>
              <td class="num ${pnlClass(currSum.net - baseSum.net)}"><strong>${escapeHtml(formatMoney(currSum.net - baseSum.net))}</strong></td>
            </tr>
            <tr>
              <td><strong>Win Rate</strong></td>
              <td class="num">${escapeHtml(formatPct(baseSum.winRate))}</td>
              <td class="num">${escapeHtml(formatPct(currSum.winRate))}</td>
              <td class="num ${pnlClass(wrDelta)}">${escapeHtml(formatDeltaPts(wrDelta))}</td>
            </tr>
            <tr>
              <td><strong>Expectancy ($/trade)</strong></td>
              <td class="num ${pnlClass(baseSum.avg)}">${escapeHtml(formatMoney(baseSum.avg))}</td>
              <td class="num ${pnlClass(currSum.avg)}">${escapeHtml(formatMoney(currSum.avg))}</td>
              <td class="num ${pnlClass(avgDelta)}">${escapeHtml(formatMoney(avgDelta))}</td>
            </tr>
            <tr>
              <td><strong>Avg Winner</strong></td>
              <td class="num profit">${escapeHtml(formatMoney(baseSum.aw))}</td>
              <td class="num profit">${escapeHtml(formatMoney(currSum.aw))}</td>
              <td class="num ${pnlClass(awDelta)}">${escapeHtml(formatMoney(awDelta))}</td>
            </tr>
            <tr>
              <td><strong>Avg Loser</strong></td>
              <td class="num loss">${escapeHtml(formatMoney(baseSum.al))}</td>
              <td class="num loss">${escapeHtml(formatMoney(currSum.al))}</td>
              <td class="num ${pnlClass(alDelta)}">${escapeHtml(formatMoney(alDelta))}</td>
            </tr>
            <tr>
              <td><strong>Profit Factor</strong></td>
              <td class="num">${escapeHtml(formatPf(baseSum.pf))}</td>
              <td class="num">${escapeHtml(formatPf(currSum.pf))}</td>
              <td class="num ${pnlClass(pfDelta)}">${escapeHtml(formatDeltaPf(pfDelta))}</td>
            </tr>
            <tr>
              <td><strong>Max Drawdown</strong></td>
              <td class="num loss">${escapeHtml(formatMoney(baseSum.maxDd))}</td>
              <td class="num loss">${escapeHtml(formatMoney(currSum.maxDd))}</td>
              <td class="num ${pnlClass(ddDelta)}">${escapeHtml(formatMoney(ddDelta))}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="yoy-bridge-box">
        <h3>P&amp;L Bridge: ${baseSum.year} → ${currSum.year}</h3>
        ${bridge ? `
          <div class="bridge-list">
            <div class="bridge-row">
              <span>${bridge.baseYear} Baseline</span>
              <span></span>
              <span class="bridge-val ${pnlClass(bridge.baseNet)}">${escapeHtml(formatMoney(bridge.baseNet))}</span>
            </div>
            ${bridgeStepRow("Volume Effect", bridge.volume)}
            ${bridgeStepRow("Win Rate Effect", bridge.winRate)}
            ${bridgeStepRow("Avg Win Effect", bridge.avgWin)}
            ${bridgeStepRow("Avg Loss Effect", bridge.avgLoss)}
            ${bridgeStepRow("Total Change (Δ)", bridge.delta, true)}
            <div class="bridge-row total">
              <span>${bridge.currYear} Actual</span>
              <span></span>
              <span class="bridge-val ${pnlClass(bridge.currNet)}">${escapeHtml(formatMoney(bridge.currNet))}</span>
            </div>
          </div>
          <p class="bridge-note">Exact algebraic decomposition: Baseline (${escapeHtml(formatMoney(bridge.baseNet))}) + Volume + Win Rate + Avg Win + Avg Loss = ${escapeHtml(formatMoney(bridge.currNet))}.</p>
        ` : '<div class="empty-state">Unable to compute P&L bridge for selected years.</div>'}
      </div>
    </div>
  `;
}

function downloadTextFile(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let lastReportTrigger = null;

function openReportModal(report, { unmappedFilters = [], notes = [], trigger = null } = {}) {
  if (trigger) {
    lastReportTrigger = trigger;
  } else if (document.activeElement && document.activeElement !== document.body && !els.reportModal.contains(document.activeElement)) {
    lastReportTrigger = document.activeElement;
  }
  state.reports.currentReport = report;
  els.reportTitle.textContent = report.title || "Performance Report";
  els.reportMeta.textContent = report.generated_at ? `Generated ${report.generated_at}` : "";
  const noteParts = [...notes];
  if (unmappedFilters.length) {
    noteParts.push(`Legacy server report omits Trade Lab-only filters: ${unmappedFilters.join(", ")}.`);
  }
  if (noteParts.length) {
    els.reportNote.textContent = `Note: ${noteParts.join(" ")}`;
    els.reportNote.hidden = false;
  } else {
    els.reportNote.hidden = true;
    els.reportNote.textContent = "";
  }
  els.reportFrame.srcdoc = report.html || "";
  els.reportBackdrop.hidden = false;
  els.reportModal.hidden = false;
  document.body.style.overflow = "hidden";
  els.reportClose.focus();
}

function closeReportModal() {
  els.reportModal.hidden = true;
  els.reportBackdrop.hidden = true;
  document.body.style.overflow = "";
  if (lastReportTrigger && typeof lastReportTrigger.focus === "function" && lastReportTrigger.isConnected) {
    lastReportTrigger.focus();
  }
  lastReportTrigger = null;
}

function sortValue(trade, key) {
  if (key === "fees_total") return trade.fees ? Number(trade.fees.total) : null;
  return trade[key];
}

function renderJournal(filtered) {
  els.journalCaption.textContent = `Showing ${filtered.length} of ${state.allTrades.length} trades · click any column header to sort · click any row to inspect`;
  const { key, dir } = state.sort;
  const factor = dir === "asc" ? 1 : -1;
  const rows = [...filtered].sort((a, b) => {
    const va = sortValue(a, key);
    const vb = sortValue(b, key);
    if (va === null || va === undefined || va === "") return 1;
    if (vb === null || vb === undefined || vb === "") return -1;
    if (typeof va === "number" && typeof vb === "number") return (va - vb) * factor;
    return String(va).localeCompare(String(vb)) * factor;
  });

  els.sortHeaders.forEach((th) => {
    if (th.dataset.sort === key) th.setAttribute("aria-sort", dir === "asc" ? "ascending" : "descending");
    else th.removeAttribute("aria-sort");
  });

  if (!rows.length) {
    els.journalBody.innerHTML = '<tr><td colspan="12" class="empty-state">No trades match the active filters.</td></tr>';
    return;
  }

  els.journalBody.innerHTML = rows
    .map((t) => {
      const feeCell = t.fees
        ? escapeHtml(formatDollars(t.fees.total))
        : `<span class="fee-badge ${escapeHtml(t.fee_match_status)}">${escapeHtml(feeStatusLabel(t.fee_match_status))}</span>`;
      const vixText = t.entry_vix_prior_close !== null && t.entry_vix_prior_close !== undefined
        ? Number(t.entry_vix_prior_close).toFixed(1)
        : "—";
      return `
        <tr data-open-trade="${escapeHtml(t.trade_id)}" tabindex="0">
          <td>${escapeHtml(formatShortDate(t.opened_at))}</td>
          <td>${t.closed_at ? escapeHtml(formatShortDate(t.closed_at)) : "—"}</td>
          <td><strong>${escapeHtml(t.symbol)}</strong></td>
          <td>${escapeHtml(strategyLabel(t.strategy_type))}</td>
          <td class="num">${t.dte_at_entry ?? "—"}</td>
          <td class="num">${t.hold_days !== null && t.hold_days !== undefined ? `${t.hold_days}d` : "—"}</td>
          <td class="num ${pnlClass(t.gross_pnl)}"><strong>${escapeHtml(formatMoney(t.gross_pnl))}</strong></td>
          <td class="num">${feeCell}</td>
          <td class="num ${pnlClass(t.after_cost_pnl)}">${escapeHtml(formatMoney(t.after_cost_pnl))}</td>
          <td class="num ${pnlClass(t.r_multiple)}">${escapeHtml(formatR(t.r_multiple))}</td>
          <td class="num">${escapeHtml(vixText)}</td>
          <td><span class="status-pill ${!TERMINAL_STATUSES.has(t.status) ? "open" : ""}">${escapeHtml(t.status)}</span></td>
        </tr>
      `;
    })
    .join("");

  els.journalBody.querySelectorAll("tr[data-open-trade]").forEach((row) => {
    row.addEventListener("click", () => drawer.open(row.dataset.openTrade));
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        drawer.open(row.dataset.openTrade);
      }
    });
  });
}

function renderCalendar(filtered) {
  if (!state.calMonth) {
    state.calMonth = resolveCalendarMonth(filtered, state.filters.month);
  }
  const { year, month } = state.calMonth;
  const label = new Date(Date.UTC(year, month - 1, 1)).toLocaleString("en-US", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  const weeks = buildCalendarWeeks(filtered, year, month);
  const monthNet = weeks.reduce((sum, w) => sum + w.weekNet, 0);
  const monthTrades = weeks.reduce((sum, w) => sum + w.weekTrades, 0);
  els.calTitle.textContent = label;
  els.calSubtitle.innerHTML = `${monthTrades} closed trade${monthTrades === 1 ? "" : "s"} · Gross <strong class="${pnlClass(monthNet)}">${escapeHtml(formatMoney(monthNet))}</strong>`;

  const headers = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Week Gross"]
    .map((d) => `<div>${d}</div>`)
    .join("");

  const weekRows = weeks
    .map((week) => {
      const dayCells = week.days
        .map((day) => {
          const chips = day.rows
            .map(
              (t) =>
                `<button type="button" class="cal-chip" data-open-trade="${escapeHtml(t.trade_id)}"><span>${escapeHtml(t.symbol)}</span><strong class="${pnlClass(t.gross_pnl)}">${escapeHtml(formatMoney(t.gross_pnl))}</strong></button>`
            )
            .join("");
          return `
            <div class="cal-day ${day.inMonth ? "" : "outside"}">
              <div class="cal-day-head">
                <strong>${day.dayNum}</strong>
                ${day.rows.length ? `<span class="${pnlClass(day.dayNet)}">${escapeHtml(formatMoney(day.dayNet))}</span>` : ""}
              </div>
              <div class="cal-trades">${chips}</div>
            </div>
          `;
        })
        .join("");
      return `
        <div class="cal-week-row">
          ${dayCells}
          <aside class="cal-week-total">
            <span>Week Gross</span>
            <strong class="${pnlClass(week.weekNet)}">${escapeHtml(formatMoney(week.weekNet))}</strong>
            <small>${week.weekTrades} trade${week.weekTrades === 1 ? "" : "s"}</small>
          </aside>
        </div>
      `;
    })
    .join("");

  els.calGrid.innerHTML = `<div class="cal-header-row">${headers}</div>${weekRows}`;
  els.calGrid.querySelectorAll("[data-open-trade]").forEach((btn) => {
    btn.addEventListener("click", () => drawer.open(btn.dataset.openTrade));
  });
}

function selectTab(tabName, updateUrl = true) {
  const selected = ALLOWED_TABS.has(tabName) ? tabName : "overview";
  state.filters.tab = selected;
  els.tabs.forEach((btn) => btn.setAttribute("aria-selected", String(btn.dataset.tab === selected)));
  els.panels.forEach((panel) => { panel.hidden = panel.dataset.panel !== selected; });
  if (updateUrl) writeFiltersToUrl(state.filters);
}

function renderAll(updateUrl = false) {
  syncFilterControls();
  const filtered = applyFilters(state.allTrades, state.filters);
  els.scopeCount.textContent = `${filtered.length} / ${state.allTrades.length} trades`;
  renderCoverage(filtered);
  renderActiveChips();
  renderOverview(filtered);
  renderExitsAndReturns(filtered);
  renderExplore(filtered);
  renderRiskAndAccount(filtered);
  renderSimulator(filtered);
  renderReports();
  renderJournal(filtered);
  renderCalendar(filtered);
  selectTab(state.filters.tab, updateUrl);
}

// Wire controls
populatePivotControls();
populateSimulatorDims();

els.simDim.addEventListener("change", () => {
  state.simulate.dim = els.simDim.value;
  populateSimulatorValues(applyFilters(state.allTrades, state.filters));
});

els.simAdd.addEventListener("click", () => {
  const dimension = els.simDim.value;
  const value = els.simVal.value;
  if (!dimension || !value) return;
  const existing = state.simulate.rules.find((r) => r.dimension === dimension && r.value === value);
  if (existing) {
    existing.enabled = true;
  } else {
    const selectedOpt = els.simVal.options[els.simVal.selectedIndex];
    const label = selectedOpt?.dataset?.label || value;
    state.simulate.rules.push({
      id: `r${state.simulate.nextRuleId++}`,
      dimension,
      value,
      label,
      enabled: true,
    });
  }
  renderSimulator(applyFilters(state.allTrades, state.filters));
});

els.simClear.addEventListener("click", () => {
  state.simulate.rules = [];
  renderSimulator(applyFilters(state.allTrades, state.filters));
});

els.closeMonthYear.addEventListener("change", () => {
  state.reports.closeMonthYear = Number(els.closeMonthYear.value);
  renderReports();
});

els.yoyBase.addEventListener("change", () => {
  const nextBase = Number(els.yoyBase.value);
  if (nextBase === Number(state.reports.yoyCurr)) {
    state.reports.yoyCurr = state.reports.yoyBase;
  }
  state.reports.yoyBase = nextBase;
  renderReports();
});

els.yoyCurr.addEventListener("change", () => {
  const nextCurr = Number(els.yoyCurr.value);
  if (nextCurr === Number(state.reports.yoyBase)) {
    state.reports.yoyBase = state.reports.yoyCurr;
  }
  state.reports.yoyCurr = nextCurr;
  renderReports();
});

els.buildReportBtn.addEventListener("click", async () => {
  els.buildReportBtn.disabled = true;
  const prevLabel = els.buildReportBtn.textContent;
  els.buildReportBtn.textContent = "Building…";
  els.errorBanner.hidden = true;
  try {
    const { params, unmapped, notes } = buildPerformanceReportQuery(state.filters, {
      fromYear: state.reports.yoyBase,
      toYear: state.reports.yoyCurr,
    });
    const res = await fetch(`/api/performance-report?${params.toString()}`, {
      headers: { "X-Dashboard-Token": token },
      cache: "no-store",
    });
    const body = await res.json().catch(() => null);
    if (!res.ok || !body || !body.html) {
      throw new Error((body && body.error) || `Report failed (${res.status})`);
    }
    openReportModal(body, { unmappedFilters: unmapped, notes, trigger: els.buildReportBtn });
  } catch (err) {
    els.errorBanner.textContent = err.message || "Could not build performance report.";
    els.errorBanner.hidden = false;
  } finally {
    els.buildReportBtn.disabled = false;
    els.buildReportBtn.textContent = prevLabel;
  }
});

els.reportDownloadHtml.addEventListener("click", () => {
  const r = state.reports.currentReport;
  if (r) downloadTextFile(r.filename_html || "performance-report.html", r.html || "", "text/html;charset=utf-8");
});
els.reportDownloadMd.addEventListener("click", () => {
  const r = state.reports.currentReport;
  if (r) downloadTextFile(r.filename_md || "performance-report.md", r.markdown || "", "text/markdown;charset=utf-8");
});
els.reportPrint.addEventListener("click", () => {
  els.reportFrame?.contentWindow?.print();
});
els.reportClose.addEventListener("click", closeReportModal);
els.reportBackdrop.addEventListener("click", closeReportModal);
els.reportFrame.addEventListener("load", () => {
  try {
    els.reportFrame.contentDocument?.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !els.reportModal.hidden) closeReportModal();
    });
  } catch { /* ignore cross-origin restrictions if any */ }
});
document.addEventListener("keydown", (event) => {
  if (els.reportModal.hidden) return;
  if (event.key === "Escape") {
    closeReportModal();
    return;
  }
  if (event.key === "Tab") {
    const focusables = [...els.reportModal.querySelectorAll('button:not([disabled]), iframe, [tabindex]:not([tabindex="-1"])')];
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }
});

els.pivotRow.addEventListener("change", () => {
  const next = els.pivotRow.value;
  if (next === state.explore.colDim) {
    state.explore.colDim = state.explore.rowDim;
  }
  state.explore.rowDim = next;
  state.explore.selectedCell = null;
  renderExplore(applyFilters(state.allTrades, state.filters));
});

els.pivotCol.addEventListener("change", () => {
  const next = els.pivotCol.value;
  if (next === state.explore.rowDim) {
    state.explore.rowDim = state.explore.colDim;
  }
  state.explore.colDim = next;
  state.explore.selectedCell = null;
  renderExplore(applyFilters(state.allTrades, state.filters));
});

els.pivotSwap.addEventListener("click", () => {
  const prevRow = state.explore.rowDim;
  state.explore.rowDim = state.explore.colDim;
  state.explore.colDim = prevRow;
  state.explore.selectedCell = null;
  renderExplore(applyFilters(state.allTrades, state.filters));
});

els.pivotMetric.addEventListener("change", () => {
  state.explore.metric = els.pivotMetric.value;
  renderExplore(applyFilters(state.allTrades, state.filters));
});

els.tabs.forEach((btn) => {
  btn.addEventListener("click", () => selectTab(btn.dataset.tab, true));
});

els.filterInputs.forEach((input) => {
  const evt = input.tagName === "INPUT" ? "input" : "change";
  input.addEventListener(evt, () => {
    state.filters[input.dataset.filter] = input.value;
    renderAll(true);
  });
});

els.clearFilters.addEventListener("click", () => {
  const currentTab = state.filters.tab;
  state.filters = { ...defaultFilters(), tab: currentTab };
  renderAll(true);
});

els.sortHeaders.forEach((th) => {
  th.addEventListener("click", () => {
    const key = th.dataset.sort;
    if (state.sort.key === key) state.sort.dir = state.sort.dir === "asc" ? "desc" : "asc";
    else state.sort = { key, dir: "desc" };
    renderJournal(applyFilters(state.allTrades, state.filters));
  });
});

const stepCalendar = (delta) => {
  if (!state.calMonth) return;
  state.calMonth = shiftMonth(state.calMonth.year, state.calMonth.month, delta);
  state.filters.month = `${state.calMonth.year}-${String(state.calMonth.month).padStart(2, "0")}`;
  writeFiltersToUrl(state.filters);
  renderCalendar(applyFilters(state.allTrades, state.filters));
};
els.calPrev.addEventListener("click", () => stepCalendar(-1));
els.calNext.addEventListener("click", () => stepCalendar(1));

// Sync journal integration (reuses existing dashboard_server endpoints)
let syncTimer = null;
function renderSync(result) {
  const s = result.state || "error";
  els.syncStatus.dataset.state = s;
  els.syncStatus.textContent = result.message || "Sync unavailable.";
  els.syncBtn.disabled = !result.available || s === "running";
  if (s === "running") {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(refreshSync, 1000);
    return;
  }
  let reload = false;
  try {
    reload = sessionStorage.getItem("other-workspace-sync-pending") === "1";
    sessionStorage.removeItem("other-workspace-sync-pending");
  } catch { /* ignore */ }
  if (reload && (s === "success" || s === "warning")) loadData();
}

async function refreshSync() {
  if (!token || token.startsWith("__")) {
    renderSync({ available: false, state: "unavailable", message: "Serve dashboard to sync." });
    return;
  }
  try {
    const res = await fetch("/api/sync-journal/status", {
      headers: { "X-Dashboard-Token": token },
      cache: "no-store",
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Sync status unavailable.");
    renderSync(data);
  } catch (err) {
    renderSync({ available: false, state: "error", message: err.message || "Sync unavailable." });
  }
}

els.syncBtn.addEventListener("click", async () => {
  els.syncBtn.disabled = true;
  els.syncStatus.dataset.state = "running";
  els.syncStatus.textContent = "Starting journal sync…";
  try {
    const res = await fetch("/api/sync-journal", {
      method: "POST",
      headers: { "X-Dashboard-Token": token },
    });
    const data = await res.json();
    if (!res.ok && res.status !== 409) throw new Error(data.error || data.message || "Sync failed.");
    try { sessionStorage.setItem("other-workspace-sync-pending", "1"); } catch { /* ignore */ }
    renderSync(data);
  } catch (err) {
    renderSync({ available: true, state: "error", message: err.message || "Sync failed." });
  }
});

async function loadData() {
  els.errorBanner.hidden = true;
  try {
    const headers = { "X-Dashboard-Token": token };
    const [factsRes, accountRes] = await Promise.all([
      fetch("/api/other/facts", { headers, cache: "no-store" }),
      fetch("/api/other/account", { headers, cache: "no-store" }),
    ]);
    const [factsData, accountData] = await Promise.all([factsRes.json(), accountRes.json()]);
    if (!factsRes.ok) throw new Error(factsData.error || "Failed to load trade facts.");
    if (!accountRes.ok) throw new Error(accountData.error || "Failed to load account coverage.");
    state.allTrades = factsData.trades || [];
    state.account = accountData;
    state.calMonth = resolveCalendarMonth(state.allTrades, state.filters.month);
    populateFilterOptions(state.allTrades);
    renderAll(false);
  } catch (err) {
    els.errorBanner.textContent = err.message || "Could not load workspace data.";
    els.errorBanner.hidden = false;
  }
}

refreshSync();
loadData();
