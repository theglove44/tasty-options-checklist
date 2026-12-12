import { dteBucket } from "./format.js";

export const TERMINAL_STATUSES = new Set(["CLOSED", "EXPIRED"]);
export const ALLOWED_TABS = new Set(["overview", "exits", "explore", "risk", "simulate", "reports", "journal", "calendar"]);

export function defaultFilters() {
  return {
    tab: "overview",
    period: "all",
    strategy: "",
    symbol: "",
    dte: "",
    vix: "",
    status: "",
    q: "",
    month: "",
  };
}

export function readFiltersFromUrl(search = window.location.search) {
  const params = new URLSearchParams(search);
  const base = defaultFilters();
  const tab = params.get("tab") || "overview";
  return {
    tab: ALLOWED_TABS.has(tab) ? tab : "overview",
    period: params.get("period") || base.period,
    strategy: params.get("strategy") || "",
    symbol: params.get("symbol") || "",
    dte: params.get("dte") || "",
    vix: params.get("vix") || "",
    status: params.get("status") || "",
    q: params.get("q") || "",
    month: params.get("month") || "",
  };
}

export function writeFiltersToUrl(filters) {
  const url = new URL(window.location.href);
  const keys = ["tab", "period", "strategy", "symbol", "dte", "vix", "status", "q", "month"];
  for (const key of keys) {
    const val = filters[key];
    const isDefault = (key === "tab" && val === "overview") || (key === "period" && val === "all") || !val;
    if (isDefault) url.searchParams.delete(key);
    else url.searchParams.set(key, val);
  }
  window.history.replaceState(null, "", url);
}

export function tradeDateKey(trade) {
  const raw = trade.closed_at || trade.opened_at || "";
  return raw ? String(raw).slice(0, 10) : "";
}

export function discoverPeriods(trades, today = new Date()) {
  const currentYear = today.getUTCFullYear();
  const years = new Set();
  for (const trade of trades) {
    const key = tradeDateKey(trade);
    if (key.length >= 4) {
      const yr = Number(key.slice(0, 4));
      if (Number.isFinite(yr)) years.add(yr);
    }
  }
  const periods = [
    { key: "all", label: "All time" },
    { key: "ytd", label: `${currentYear} YTD` },
    { key: "last90", label: "Last 90d" },
  ];
  for (const yr of [...years].sort((a, b) => b - a)) {
    if (yr !== currentYear) periods.push({ key: `y${yr}`, label: String(yr) });
  }
  return periods;
}

export function matchesPeriod(trade, period, today = new Date()) {
  if (!period || period === "all") return true;
  const dateStr = tradeDateKey(trade);
  if (!dateStr) return false;
  const currentYear = today.getUTCFullYear();
  if (period === "ytd") return dateStr.startsWith(`${currentYear}-`);
  if (period === "last90") {
    const cutoff = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - 90));
    return dateStr >= cutoff.toISOString().slice(0, 10);
  }
  if (period.startsWith("y")) {
    return dateStr.startsWith(`${period.slice(1)}-`);
  }
  return true;
}

export function applyFilters(trades, filters, today = new Date()) {
  const q = (filters.q || "").trim().toLowerCase();
  return trades.filter((trade) => {
    if (!matchesPeriod(trade, filters.period, today)) return false;
    if (filters.strategy && trade.strategy_type !== filters.strategy) return false;
    if (filters.symbol && String(trade.symbol || "").toUpperCase() !== filters.symbol.toUpperCase()) return false;
    if (filters.dte && dteBucket(trade.dte_at_entry) !== filters.dte) return false;
    if (filters.vix && (trade.entry_vix_regime || "Unknown") !== filters.vix) return false;
    if (filters.status === "closed" && !TERMINAL_STATUSES.has(trade.status)) return false;
    if (filters.status === "open" && TERMINAL_STATUSES.has(trade.status)) return false;
    if (q) {
      const hay = [
        trade.symbol,
        trade.strategy_type,
        trade.trade_id,
        ...(trade.tags || []),
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export function computeSummary(trades) {
  const closed = trades.filter((t) => TERMINAL_STATUSES.has(t.status));
  const realised = closed.filter((t) => t.gross_pnl !== null && t.gross_pnl !== undefined);
  const open = trades.filter((t) => !TERMINAL_STATUSES.has(t.status));

  let grossNet = 0;
  let wins = 0;
  let losses = 0;
  let grossWin = 0;
  let grossLoss = 0;
  let verifiedFeeCount = 0;
  let totalFees = 0;
  let afterCostNet = 0;
  const rValues = [];

  for (const t of realised) {
    const p = Number(t.gross_pnl);
    grossNet += p;
    if (p > 0) {
      wins += 1;
      grossWin += p;
    } else if (p < 0) {
      losses += 1;
      grossLoss += Math.abs(p);
    }
    if (t.after_cost_pnl !== null && t.after_cost_pnl !== undefined && t.fees) {
      verifiedFeeCount += 1;
      totalFees += Number(t.fees.total || 0);
      afterCostNet += Number(t.after_cost_pnl);
    }
    if (t.r_multiple !== null && t.r_multiple !== undefined) {
      rValues.push(Number(t.r_multiple));
    }
  }

  const ordered = [...realised].sort((a, b) =>
    String(a.closed_at || "").localeCompare(String(b.closed_at || "")) ||
    String(a.trade_id).localeCompare(String(b.trade_id))
  );
  let cum = 0;
  let peak = 0;
  let maxDd = 0;
  for (const t of ordered) {
    cum += Number(t.gross_pnl);
    if (cum > peak) peak = cum;
    const dd = cum - peak;
    if (dd < maxDd) maxDd = dd;
  }

  const n = realised.length;
  const avgWin = wins ? grossWin / wins : null;
  const avgLoss = losses ? grossLoss / losses : null;
  const winRate = n ? wins / n : null;
  const breakeven = avgWin && avgLoss ? avgLoss / (avgWin + avgLoss) : null;
  const expectancy = n ? grossNet / n : null;
  const pf = grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : null;
  const avgR = rValues.length ? rValues.reduce((a, b) => a + b, 0) / rValues.length : null;
  const openKnownRisk = open.reduce((sum, t) => sum + (t.max_risk ? Number(t.max_risk) : 0), 0);

  return {
    totalCount: trades.length,
    closedCount: closed.length,
    knownPnlCount: n,
    openCount: open.length,
    openKnownRisk,
    grossNet,
    verifiedFeeCount,
    totalFees,
    afterCostNet: verifiedFeeCount ? afterCostNet : null,
    winRate,
    breakeven,
    avgWin,
    avgLoss,
    expectancy,
    pf,
    maxDd,
    avgR,
    rSample: rValues.length,
  };
}

export function computeEquitySeries(trades) {
  const realised = trades
    .filter((t) => TERMINAL_STATUSES.has(t.status) && t.gross_pnl !== null && t.gross_pnl !== undefined)
    .sort(
      (a, b) =>
        String(a.closed_at || "").localeCompare(String(b.closed_at || "")) ||
        String(a.trade_id).localeCompare(String(b.trade_id))
    );
  let cum = 0;
  let peak = 0;
  return realised.map((t, index) => {
    cum = Number((cum + Number(t.gross_pnl)).toFixed(2));
    if (cum > peak) peak = cum;
    const dd = Number((cum - peak).toFixed(2));
    return {
      index,
      trade_id: t.trade_id,
      symbol: t.symbol,
      strategy_type: t.strategy_type,
      closed_at: String(t.closed_at || "").slice(0, 10),
      gross_pnl: Number(t.gross_pnl),
      cum,
      dd,
    };
  });
}

export function groupByStrategy(trades) {
  const map = new Map();
  for (const t of trades) {
    if (!TERMINAL_STATUSES.has(t.status) || t.gross_pnl === null || t.gross_pnl === undefined) continue;
    const key = t.strategy_type || "unknown";
    const entry = map.get(key) || { key, n: 0, net: 0, wins: 0 };
    entry.n += 1;
    entry.net += Number(t.gross_pnl);
    if (Number(t.gross_pnl) > 0) entry.wins += 1;
    map.set(key, entry);
  }
  return [...map.values()].sort((a, b) => b.net - a.net);
}

export function resolveCalendarMonth(trades, requestedMonth) {
  if (requestedMonth && /^\d{4}-\d{2}$/.test(requestedMonth)) {
    const [y, m] = requestedMonth.split("-").map(Number);
    if (m >= 1 && m <= 12) return { year: y, month: m };
  }
  const closedDates = trades
    .filter((t) => TERMINAL_STATUSES.has(t.status) && t.closed_at)
    .map((t) => String(t.closed_at).slice(0, 7))
    .sort();
  if (closedDates.length) {
    const latest = closedDates[closedDates.length - 1];
    const [y, m] = latest.split("-").map(Number);
    return { year: y, month: m };
  }
  const now = new Date();
  return { year: now.getUTCFullYear(), month: now.getUTCMonth() + 1 };
}

export function shiftMonth(year, month, delta) {
  const d = new Date(Date.UTC(year, month - 1 + delta, 1));
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1 };
}

export function buildCalendarWeeks(trades, year, month) {
  const byDay = new Map();
  const prefix = `${year}-${String(month).padStart(2, "0")}-`;
  for (const t of trades) {
    if (!TERMINAL_STATUSES.has(t.status) || !t.closed_at) continue;
    const dayKey = String(t.closed_at).slice(0, 10);
    if (!dayKey.startsWith(prefix)) continue;
    const list = byDay.get(dayKey) || [];
    list.push(t);
    byDay.set(dayKey, list);
  }

  const first = new Date(Date.UTC(year, month - 1, 1));
  const startOffset = (first.getUTCDay() + 6) % 7; // Monday = 0
  const start = new Date(Date.UTC(year, month - 1, 1 - startOffset));
  const last = new Date(Date.UTC(year, month, 0));
  const endOffset = 6 - ((last.getUTCDay() + 6) % 7);
  const end = new Date(Date.UTC(year, month - 1, last.getUTCDate() + endOffset));

  const weeks = [];
  let cursor = new Date(start);
  while (cursor <= end) {
    const days = [];
    let weekNet = 0;
    let weekTrades = 0;
    for (let i = 0; i < 7; i += 1) {
      const iso = cursor.toISOString().slice(0, 10);
      const inMonth = cursor.getUTCMonth() === month - 1;
      const rows = inMonth ? byDay.get(iso) || [] : [];
      const dayNet = rows.reduce((s, r) => s + Number(r.gross_pnl || 0), 0);
      if (inMonth) {
        weekNet += dayNet;
        weekTrades += rows.length;
      }
      days.push({ iso, dayNum: cursor.getUTCDate(), inMonth, rows, dayNet });
      cursor = new Date(Date.UTC(cursor.getUTCFullYear(), cursor.getUTCMonth(), cursor.getUTCDate() + 1));
    }
    weeks.push({ days, weekNet, weekTrades });
  }
  return weeks;
}

function medianOf(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function isRealisedTrade(trade) {
  return TERMINAL_STATUSES.has(trade.status) && trade.gross_pnl !== null && trade.gross_pnl !== undefined && Number.isFinite(Number(trade.gross_pnl));
}

export function tradeProfitCapture(trade) {
  if (trade.premium_capture !== null && trade.premium_capture !== undefined && Number.isFinite(Number(trade.premium_capture))) {
    return Number(trade.premium_capture);
  }
  if (trade.pnl_pct_of_max !== null && trade.pnl_pct_of_max !== undefined && Number.isFinite(Number(trade.pnl_pct_of_max))) {
    return Number(trade.pnl_pct_of_max);
  }
  return null;
}

export function classifyExitOutcome(trade) {
  if (!isRealisedTrade(trade)) return null;
  if (Number(trade.gross_pnl) < 0) return "loss";
  const dteClose = trade.dte_at_close !== null && trade.dte_at_close !== undefined ? Number(trade.dte_at_close) : null;
  if (trade.status === "EXPIRED" || (dteClose !== null && Number.isFinite(dteClose) && dteClose <= 0)) {
    return "expiry";
  }
  return "early";
}

export function computeExitBreakdown(trades) {
  const realised = trades.filter(isRealisedTrade);
  const defs = [
    { key: "early", label: "Early Close (Profit)" },
    { key: "expiry", label: "Held to Expiry (Profit)" },
    { key: "loss", label: "Closed at Loss" },
  ];
  const buckets = new Map(defs.map((d) => [d.key, { ...d, count: 0, grossNet: 0, holdSum: 0, holdCount: 0, capSum: 0, capCount: 0 }]));

  for (const t of realised) {
    const key = classifyExitOutcome(t);
    const entry = buckets.get(key);
    if (!entry) continue;
    entry.count += 1;
    entry.grossNet += Number(t.gross_pnl);
    if (t.hold_days !== null && t.hold_days !== undefined && Number.isFinite(Number(t.hold_days))) {
      entry.holdSum += Number(t.hold_days);
      entry.holdCount += 1;
    }
    const cap = tradeProfitCapture(t);
    if (cap !== null) {
      entry.capSum += cap;
      entry.capCount += 1;
    }
  }

  const totalRealised = realised.length;
  return {
    totalRealised,
    rows: defs.map((d) => {
      const e = buckets.get(d.key);
      return {
        key: e.key,
        label: e.label,
        count: e.count,
        share: totalRealised ? e.count / totalRealised : 0,
        grossNet: Number(e.grossNet.toFixed(2)),
        avgHoldDays: e.holdCount ? e.holdSum / e.holdCount : null,
        avgCapture: e.capCount ? e.capSum / e.capCount : null,
      };
    }),
  };
}

export function computeProfitCaptureHistogram(trades) {
  const realised = trades.filter(isRealisedTrade);
  const defs = [
    { key: "neg", label: "< 0%", tone: "loss", match: (c) => c < 0 },
    { key: "0-25", label: "0–25%", tone: "profit", match: (c) => c >= 0 && c < 0.25 },
    { key: "25-50", label: "25–50%", tone: "profit", match: (c) => c >= 0.25 && c < 0.5 },
    { key: "50-75", label: "50–75%", tone: "profit", match: (c) => c >= 0.5 && c < 0.75 },
    { key: "75-100", label: "75–99%", tone: "profit", match: (c) => c >= 0.75 && c < 1.0 },
    { key: "100+", label: "100%+", tone: "profit", match: (c) => c >= 1.0 },
  ];
  const buckets = defs.map((d) => ({ key: d.key, label: d.label, tone: d.tone, count: 0, grossNet: 0 }));
  const values = [];

  for (const t of realised) {
    const cap = tradeProfitCapture(t);
    if (cap === null) continue;
    values.push(cap);
    const idx = defs.findIndex((d) => d.match(cap));
    if (idx >= 0) {
      buckets[idx].count += 1;
      buckets[idx].grossNet += Number(t.gross_pnl);
    }
  }

  const sample = values.length;
  return {
    sample,
    eligible: realised.length,
    avgCapture: sample ? values.reduce((a, b) => a + b, 0) / sample : null,
    medianCapture: medianOf(values),
    buckets: buckets.map((b) => ({
      ...b,
      share: sample ? b.count / sample : 0,
      grossNet: Number(b.grossNet.toFixed(2)),
    })),
  };
}

export function computeCaptureHoldScatter(trades) {
  const points = [];
  for (const t of trades) {
    if (!isRealisedTrade(t)) continue;
    if (t.hold_days === null || t.hold_days === undefined || !Number.isFinite(Number(t.hold_days))) continue;
    const cap = tradeProfitCapture(t);
    if (cap === null) continue;
    points.push({
      trade_id: t.trade_id,
      symbol: t.symbol,
      strategy_type: t.strategy_type,
      closed_at: String(t.closed_at || "").slice(0, 10),
      hold_days: Number(t.hold_days),
      capture: cap,
      capturePct: Number((cap * 100).toFixed(1)),
      gross_pnl: Number(t.gross_pnl),
      dte_at_close: t.dte_at_close ?? null,
      outcome: classifyExitOutcome(t),
    });
  }
  return points.sort((a, b) => a.hold_days - b.hold_days || String(a.trade_id).localeCompare(String(b.trade_id)));
}

export function computeRMultipleHistogram(trades) {
  const realised = trades.filter(isRealisedTrade);
  const defs = [
    { key: "lte-1", label: "≤ -1.0R", rorLabel: "≤ -100% RoR", tone: "loss", match: (r) => r <= -1.0 },
    { key: "-1to-0.5", label: "-1 to -0.5R", rorLabel: "-100% to -50% RoR", tone: "loss", match: (r) => r > -1.0 && r <= -0.5 },
    { key: "-0.5to0", label: "-0.5 to 0R", rorLabel: "-50% to 0% RoR", tone: "loss", match: (r) => r > -0.5 && r < 0 },
    { key: "0to0.25", label: "0 to +0.25R", rorLabel: "0% to +25% RoR", tone: "profit", match: (r) => r >= 0 && r < 0.25 },
    { key: "0.25to0.5", label: "+0.25 to +0.5R", rorLabel: "+25% to +50% RoR", tone: "profit", match: (r) => r >= 0.25 && r < 0.5 },
    { key: "0.5to1", label: "+0.5 to +1.0R", rorLabel: "+50% to +100% RoR", tone: "profit", match: (r) => r >= 0.5 && r < 1.0 },
    { key: "gte1", label: "≥ +1.0R", rorLabel: "≥ +100% RoR", tone: "profit", match: (r) => r >= 1.0 },
  ];
  const buckets = defs.map((d) => ({ key: d.key, label: d.label, rorLabel: d.rorLabel, tone: d.tone, count: 0, grossNet: 0 }));
  const rValues = [];

  for (const t of realised) {
    if (t.r_multiple === null || t.r_multiple === undefined || !Number.isFinite(Number(t.r_multiple))) continue;
    const r = Number(t.r_multiple);
    rValues.push(r);
    const idx = defs.findIndex((d) => d.match(r));
    if (idx >= 0) {
      buckets[idx].count += 1;
      buckets[idx].grossNet += Number(t.gross_pnl);
    }
  }

  const sample = rValues.length;
  const avgR = sample ? rValues.reduce((a, b) => a + b, 0) / sample : null;
  return {
    sample,
    eligible: realised.length,
    avgR,
    medianR: medianOf(rValues),
    avgRorPct: avgR !== null ? avgR * 100 : null,
    buckets: buckets.map((b) => ({
      ...b,
      share: sample ? b.count / sample : 0,
      grossNet: Number(b.grossNet.toFixed(2)),
    })),
  };
}

export function computeCapitalEfficiency(trades) {
  const realised = trades.filter(isRealisedTrade);
  const byStrat = new Map();
  let sample = 0;
  let totalGross = 0;
  let totalHoldDays = 0;
  let rawHoldSum = 0;
  let pnlPerDaySum = 0;

  for (const t of realised) {
    if (t.hold_days === null || t.hold_days === undefined || !Number.isFinite(Number(t.hold_days))) continue;
    const hold = Number(t.hold_days);
    const effHold = Math.max(hold, 1);
    const pnl = Number(t.gross_pnl);
    const perDay = t.pnl_per_day !== null && t.pnl_per_day !== undefined && Number.isFinite(Number(t.pnl_per_day))
      ? Number(t.pnl_per_day)
      : pnl / effHold;

    sample += 1;
    totalGross += pnl;
    totalHoldDays += effHold;
    rawHoldSum += hold;
    pnlPerDaySum += perDay;

    const key = t.strategy_type || "unknown";
    const entry = byStrat.get(key) || { key, n: 0, grossNet: 0, rawHoldSum: 0, effHoldSum: 0, perDaySum: 0 };
    entry.n += 1;
    entry.grossNet += pnl;
    entry.rawHoldSum += hold;
    entry.effHoldSum += effHold;
    entry.perDaySum += perDay;
    byStrat.set(key, entry);
  }

  const byStrategy = [...byStrat.values()]
    .map((e) => ({
      key: e.key,
      n: e.n,
      grossNet: Number(e.grossNet.toFixed(2)),
      avgHoldDays: e.rawHoldSum / e.n,
      avgPnlPerDay: e.perDaySum / e.n,
      weightedPnlPerDay: e.effHoldSum > 0 ? e.grossNet / e.effHoldSum : null,
    }))
    .sort((a, b) => b.avgPnlPerDay - a.avgPnlPerDay || b.grossNet - a.grossNet);

  return {
    sample,
    eligible: realised.length,
    totalGross: Number(totalGross.toFixed(2)),
    totalHoldDays,
    avgHoldDays: sample ? rawHoldSum / sample : null,
    avgPnlPerDay: sample ? pnlPerDaySum / sample : null,
    weightedPnlPerDay: totalHoldDays > 0 ? totalGross / totalHoldDays : null,
    byStrategy,
  };
}

export function computeFeeDragSummary(trades) {
  const realised = trades.filter(isRealisedTrade);
  let verifiedCount = 0;
  let incompleteCount = 0;
  let unmatchedCount = 0;
  let verifiedGrossNet = 0;
  let verifiedAfterCostNet = 0;
  let verifiedGrossWins = 0;
  let totalFees = 0;
  let totalContracts = 0;
  const flippedTrades = [];

  for (const t of realised) {
    if (t.fee_match_status === "verified" && t.fees && t.after_cost_pnl !== null && t.after_cost_pnl !== undefined) {
      verifiedCount += 1;
      const gross = Number(t.gross_pnl);
      const afterCost = Number(t.after_cost_pnl);
      const feeTotal = Number(t.fees.total || 0);
      const qty = Math.max(Math.abs(Number(t.quantity || 1)), 1);

      verifiedGrossNet += gross;
      verifiedAfterCostNet += afterCost;
      if (gross > 0) verifiedGrossWins += gross;
      totalFees += feeTotal;
      totalContracts += qty;

      if (gross > 0 && afterCost < 0) {
        flippedTrades.push({
          trade_id: t.trade_id,
          symbol: t.symbol,
          strategy_type: t.strategy_type,
          closed_at: String(t.closed_at || "").slice(0, 10),
          gross_pnl: gross,
          fees_total: feeTotal,
          after_cost_pnl: afterCost,
        });
      }
    } else if (t.fee_match_status === "fees_incomplete") {
      incompleteCount += 1;
    } else {
      unmatchedCount += 1;
    }
  }

  flippedTrades.sort(
    (a, b) =>
      String(b.closed_at || "").localeCompare(String(a.closed_at || "")) ||
      String(a.trade_id).localeCompare(String(b.trade_id))
  );

  const eligibleCount = realised.length;
  return {
    verifiedCount,
    incompleteCount,
    unmatchedCount,
    eligibleCount,
    coverageRatio: eligibleCount ? verifiedCount / eligibleCount : null,
    verifiedGrossNet: Number(verifiedGrossNet.toFixed(2)),
    verifiedAfterCostNet: verifiedCount ? Number(verifiedAfterCostNet.toFixed(2)) : null,
    verifiedGrossWins: Number(verifiedGrossWins.toFixed(2)),
    totalFees: Number(totalFees.toFixed(2)),
    totalContracts,
    feesPerContract: totalContracts > 0 ? totalFees / totalContracts : null,
    feeDragPctOfGrossProfit: verifiedGrossWins > 0 ? totalFees / verifiedGrossWins : null,
    feeDragPctOfNetGross: verifiedGrossNet > 0 ? totalFees / verifiedGrossNet : null,
    flippedTrades,
  };
}
