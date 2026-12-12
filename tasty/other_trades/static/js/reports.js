import { sortByCloseAsc } from "./risk.js";
import { TERMINAL_STATUSES } from "./state.js";

const MONTH_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTH_LONG = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

const LEGACY_VIX_REGIMES = new Set(["<15", "15-20", "20-25", "25+", "UNKNOWN"]);

function isoYear(raw) {
  if (!raw) return null;
  const m = String(raw).match(/^(\d{4})-/);
  if (!m) return null;
  const yr = Number(m[1]);
  return Number.isFinite(yr) ? yr : null;
}

function isoYearMonth(raw) {
  if (!raw) return null;
  const m = String(raw).match(/^(\d{4})-(\d{2})/);
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  if (!Number.isFinite(year) || month < 1 || month > 12) return null;
  return { year, month };
}

function isRealisedTrade(trade) {
  return (
    TERMINAL_STATUSES.has(trade.status) &&
    trade.gross_pnl !== null &&
    trade.gross_pnl !== undefined &&
    Number.isFinite(Number(trade.gross_pnl))
  );
}

export function discoverTradeYears(trades) {
  const years = new Set();
  for (const t of trades) {
    const oy = isoYear(t.opened_at);
    const cy = isoYear(t.closed_at);
    if (oy !== null) years.add(oy);
    if (cy !== null) years.add(cy);
  }
  return [...years].sort((a, b) => b - a);
}

export function discoverClosedYears(trades) {
  const years = new Set();
  for (const t of trades) {
    if (!isRealisedTrade(t)) continue;
    const cy = isoYear(t.closed_at);
    if (cy !== null) years.add(cy);
  }
  return [...years].sort((a, b) => b - a);
}

export function computeCloseMonthGrid(trades, year) {
  const targetYear = Number(year);
  const months = Array.from({ length: 12 }, (_, idx) => {
    const m = idx + 1;
    return {
      year: targetYear,
      month: m,
      monthKey: `${targetYear}-${String(m).padStart(2, "0")}`,
      shortLabel: MONTH_SHORT[idx],
      label: `${MONTH_LONG[idx]} ${targetYear}`,
      openedCount: 0,
      closedCount: 0,
      knownPnlCount: 0,
      grossNet: 0,
      ytdCum: 0,
    };
  });

  for (const t of trades) {
    const opened = isoYearMonth(t.opened_at);
    if (opened && opened.year === targetYear) {
      months[opened.month - 1].openedCount += 1;
    }
    if (TERMINAL_STATUSES.has(t.status)) {
      const closed = isoYearMonth(t.closed_at);
      if (closed && closed.year === targetYear) {
        const entry = months[closed.month - 1];
        entry.closedCount += 1;
        if (t.gross_pnl !== null && t.gross_pnl !== undefined && Number.isFinite(Number(t.gross_pnl))) {
          entry.knownPnlCount += 1;
          entry.grossNet = Number((entry.grossNet + Number(t.gross_pnl)).toFixed(2));
        }
      }
    }
  }

  let ytd = 0;
  let yearOpenedCount = 0;
  let yearClosedCount = 0;
  let yearKnownPnlCount = 0;
  for (const m of months) {
    ytd = Number((ytd + m.grossNet).toFixed(2));
    m.ytdCum = ytd;
    yearOpenedCount += m.openedCount;
    yearClosedCount += m.closedCount;
    yearKnownPnlCount += m.knownPnlCount;
  }

  return {
    year: targetYear,
    months,
    yearOpenedCount,
    yearClosedCount,
    yearKnownPnlCount,
    yearGrossNet: ytd,
  };
}

export function computeYearSummary(trades, year) {
  const targetYear = Number(year);
  const closed = trades.filter((t) => TERMINAL_STATUSES.has(t.status) && isoYear(t.closed_at) === targetYear);
  const realised = sortByCloseAsc(closed.filter(isRealisedTrade));

  let net = 0;
  let wins = 0;
  let losses = 0;
  let grossWin = 0;
  let grossLossSigned = 0;
  let cum = 0;
  let peak = 0;
  let maxDd = 0;

  for (const t of realised) {
    const p = Number(t.gross_pnl);
    net += p;
    if (p > 0) {
      wins += 1;
      grossWin += p;
    } else if (p < 0) {
      losses += 1;
      grossLossSigned += p;
    }
    cum += p;
    if (cum > peak) peak = cum;
    const dd = cum - peak;
    if (dd < maxDd) maxDd = dd;
  }

  const n = realised.length;
  const grossLossAbs = Math.abs(grossLossSigned);
  return {
    year: targetYear,
    n,
    closed: closed.length,
    wins,
    losses,
    net: Number(net.toFixed(2)),
    winRate: n ? wins / n : null,
    avg: n ? net / n : null,
    aw: wins ? grossWin / wins : null,
    al: losses ? grossLossSigned / losses : null, // negative average loss (matches performance_yoy_bridge)
    pf: grossLossAbs > 0 ? grossWin / grossLossAbs : grossWin > 0 ? Infinity : null,
    maxDd: Number(maxDd.toFixed(2)),
  };
}

export function computeYoyBridge(base, curr) {
  if (!base || !curr || base.n <= 0 || curr.n <= 0) {
    return null;
  }
  const n1 = base.n;
  const n2 = curr.n;
  const net1 = Number(base.net);
  const net2 = Number(curr.net);
  const avg1 = Number(base.avg || 0);
  const w1 = base.wins / n1;
  const w2 = curr.wins / n2;
  const l1 = base.losses / n1;
  const l2 = curr.losses / n2;
  const aw1 = Number(base.aw || 0);
  const aw2 = Number(curr.aw || 0);
  const al1 = Number(base.al || 0);
  const al2 = Number(curr.al || 0);

  const volume = Number(((n2 - n1) * avg1).toFixed(2));
  const winRate = Number((n2 * ((w2 - w1) * aw1 + (l2 - l1) * al1)).toFixed(2));
  const avgWin = Number((n2 * w2 * (aw2 - aw1)).toFixed(2));
  const avgLoss = Number((n2 * l2 * (al2 - al1)).toFixed(2));
  const delta = Number((net2 - net1).toFixed(2));
  const sumComponents = Number((volume + winRate + avgWin + avgLoss).toFixed(2));
  const residual = Number((delta - sumComponents).toFixed(2));

  return {
    baseYear: base.year,
    currYear: curr.year,
    baseNet: Number(net1.toFixed(2)),
    currNet: Number(net2.toFixed(2)),
    delta,
    volume,
    winRate,
    avgWin,
    avgLoss,
    residual,
  };
}

export function buildPerformanceReportQuery(filters = {}, { fromYear = null, toYear = null } = {}) {
  const params = new URLSearchParams();
  const unmapped = [];
  const notes = [];

  params.set("period", filters.period || "all");
  if (fromYear) params.set("fromYear", String(fromYear));
  if (toYear) params.set("toYear", String(toYear));

  if (filters.strategy) params.append("strategy", filters.strategy);
  if (filters.symbol) params.append("symbol", String(filters.symbol).toUpperCase());

  if (filters.vix) {
    const normalizedVix = filters.vix === "Unknown" ? "UNKNOWN" : filters.vix;
    if (LEGACY_VIX_REGIMES.has(normalizedVix)) {
      params.append("vix", normalizedVix);
      notes.push(
        `VIX filter (${normalizedVix}) uses the legacy entry-day close convention in the server report (Trade Lab uses prior trading day's close), so the trade set may differ.`
      );
    } else {
      unmapped.push(`VIX (${filters.vix})`);
    }
  }

  if (filters.dte) {
    if (filters.dte === "unknown") {
      params.append("dte", "UNKNOWN");
    } else if (filters.dte === "0-7") {
      params.append("dte", "0DTE");
      params.append("dte", "1-7");
    } else {
      unmapped.push(`DTE (${filters.dte})`);
    }
  }

  if (filters.status) unmapped.push(`Status (${filters.status})`);
  if (filters.q) unmapped.push(`Search ("${filters.q}")`);

  return { params, unmapped, notes };
}
