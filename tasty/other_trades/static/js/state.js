import { dteBucket } from "./format.js";

export const TERMINAL_STATUSES = new Set(["CLOSED", "EXPIRED"]);
export const ALLOWED_TABS = new Set(["overview", "journal", "calendar"]);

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
