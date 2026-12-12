import { dteBucket, formatMoney, formatPct, formatPf, formatR, strategyLabel } from "./format.js";
import { TERMINAL_STATUSES } from "./state.js";

export const THIN_SAMPLE_CRITICAL = 5;
export const THIN_SAMPLE_WARN = 10;
export const DEFAULT_BOOTSTRAP_SEED = 20260501;
export const DEFAULT_BOOTSTRAP_ITERATIONS = 1000;

export const PIVOT_DIMENSIONS = [
  { key: "strategy", label: "Strategy", filterable: true },
  { key: "dte", label: "Entry DTE", filterable: true },
  { key: "vix", label: "Prior-Close VIX", filterable: true },
  { key: "weekday", label: "Entry Weekday", filterable: false },
  { key: "hold", label: "Hold Period", filterable: false },
  { key: "tag", label: "Tag", filterable: true },
  { key: "symbol", label: "Symbol", filterable: true },
];

export const PIVOT_METRICS = [
  { key: "expectancy", label: "Expectancy ($/trade)" },
  { key: "gross_pnl", label: "Gross P/L" },
  { key: "win_rate", label: "Win Rate" },
  { key: "profit_factor", label: "Profit Factor" },
  { key: "avg_r", label: "Avg R-Multiple" },
];

const DTE_ORDER = ["0-7", "8-21", "22-45", "46+", "unknown"];
const DTE_LABELS = {
  "0-7": "0–7 DTE",
  "8-21": "8–21 DTE",
  "22-45": "22–45 DTE",
  "46+": "46+ DTE",
  unknown: "Unknown DTE",
};

const VIX_ORDER = ["<15", "15-20", "20-25", "25+", "UNKNOWN", "Unknown"];

const WEEKDAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const WEEKDAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Unknown"];

const HOLD_ORDER = ["0-1d", "2-5d", "6-14d", "15-30d", "31+d", "Unknown"];
const HOLD_LABELS = {
  "0-1d": "0–1d",
  "2-5d": "2–5d",
  "6-14d": "6–14d",
  "15-30d": "15–30d",
  "31+d": "31+d",
  Unknown: "Unknown Hold",
};

function isRealisedTrade(trade) {
  return (
    TERMINAL_STATUSES.has(trade.status) &&
    trade.gross_pnl !== null &&
    trade.gross_pnl !== undefined &&
    Number.isFinite(Number(trade.gross_pnl))
  );
}

export function entryWeekdayBucket(openedAt) {
  if (!openedAt) return "Unknown";
  const match = String(openedAt).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!match) return "Unknown";
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  if (Number.isNaN(dt.getTime())) return "Unknown";
  return WEEKDAY_NAMES[dt.getUTCDay()] || "Unknown";
}

export function holdPeriodBucket(holdDays) {
  if (holdDays === null || holdDays === undefined || holdDays === "" || Number.isNaN(Number(holdDays))) {
    return "Unknown";
  }
  const n = Number(holdDays);
  if (!Number.isFinite(n) || n < 0) return "Unknown";
  if (n <= 1) return "0-1d";
  if (n <= 5) return "2-5d";
  if (n <= 14) return "6-14d";
  if (n <= 30) return "15-30d";
  return "31+d";
}

export function mulberry32(seed = DEFAULT_BOOTSTRAP_SEED) {
  let a = seed >>> 0;
  return function nextRandom() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function quantile(sorted, p) {
  if (!sorted.length) return null;
  if (sorted.length === 1) return sorted[0];
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sorted[lo];
  const a = sorted[lo];
  const b = sorted[hi];
  if (!Number.isFinite(a) || !Number.isFinite(b)) return b;
  return a + (b - a) * (idx - lo);
}

function computeProfitFactorFromValues(pnls) {
  let grossWin = 0;
  let grossLoss = 0;
  for (const p of pnls) {
    if (p > 0) grossWin += p;
    else if (p < 0) grossLoss += Math.abs(p);
  }
  if (grossLoss > 0) return grossWin / grossLoss;
  if (grossWin > 0) return Infinity;
  return null;
}

export function computeBootstrapCI(
  trades,
  {
    iterations = DEFAULT_BOOTSTRAP_ITERATIONS,
    confidence = 0.95,
    seed = DEFAULT_BOOTSTRAP_SEED,
    minSample = THIN_SAMPLE_CRITICAL,
  } = {}
) {
  const realised = trades.filter(isRealisedTrade);
  const pnls = realised.map((t) => Number(t.gross_pnl));
  const n = pnls.length;

  const sum = pnls.reduce((acc, v) => acc + v, 0);
  const pointExp = n ? sum / n : null;
  const pointPf = n ? computeProfitFactorFromValues(pnls) : null;

  if (n < minSample) {
    return {
      n,
      minSample,
      sufficient: false,
      confidence,
      iterations,
      seed,
      expectancy: { point: pointExp, lower: null, upper: null },
      profitFactor: { point: pointPf, lower: null, upper: null },
    };
  }

  const rng = mulberry32(seed);
  const expSamples = new Array(iterations);
  const pfSamples = [];

  for (let i = 0; i < iterations; i += 1) {
    let s = 0;
    let gw = 0;
    let gl = 0;
    for (let j = 0; j < n; j += 1) {
      const val = pnls[Math.floor(rng() * n)];
      s += val;
      if (val > 0) gw += val;
      else if (val < 0) gl += Math.abs(val);
    }
    expSamples[i] = s / n;
    if (gl > 0) pfSamples.push(gw / gl);
    else if (gw > 0) pfSamples.push(Infinity);
    else pfSamples.push(0);
  }

  expSamples.sort((a, b) => a - b);
  pfSamples.sort((a, b) => a - b);

  const alpha = (1 - confidence) / 2;
  return {
    n,
    minSample,
    sufficient: true,
    confidence,
    iterations,
    seed,
    expectancy: {
      point: pointExp,
      lower: quantile(expSamples, alpha),
      upper: quantile(expSamples, 1 - alpha),
    },
    profitFactor: {
      point: pointPf,
      lower: quantile(pfSamples, alpha),
      upper: quantile(pfSamples, 1 - alpha),
    },
  };
}

function buildTopSymbolsSet(realised, maxSymbols) {
  const counts = new Map();
  for (const t of realised) {
    const sym = String(t.symbol || "UNKNOWN").toUpperCase();
    counts.set(sym, (counts.get(sym) || 0) + 1);
  }
  if (counts.size <= maxSymbols) {
    return new Set(counts.keys());
  }
  const ranked = [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, maxSymbols)
    .map(([sym]) => sym);
  return new Set(ranked);
}

export function dimensionValuesForTrade(trade, dimKey, context = {}) {
  switch (dimKey) {
    case "strategy": {
      const key = trade.strategy_type || "unknown";
      return [{ key, label: strategyLabel(key) }];
    }
    case "dte": {
      const key = dteBucket(trade.dte_at_entry);
      return [{ key, label: DTE_LABELS[key] || key }];
    }
    case "vix": {
      const key = trade.entry_vix_regime || "Unknown";
      return [{ key, label: key }];
    }
    case "weekday": {
      const key = entryWeekdayBucket(trade.opened_at);
      return [{ key, label: key }];
    }
    case "hold": {
      const key = holdPeriodBucket(trade.hold_days);
      return [{ key, label: HOLD_LABELS[key] || key }];
    }
    case "tag": {
      const tags = Array.isArray(trade.tags) ? trade.tags.map((t) => String(t).trim()).filter(Boolean) : [];
      if (!tags.length) return [{ key: "__untagged__", label: "(Untagged)" }];
      const unique = [...new Set(tags)];
      return unique.map((tag) => ({ key: tag, label: tag }));
    }
    case "symbol": {
      const sym = String(trade.symbol || "UNKNOWN").toUpperCase();
      if (context.topSymbols && !context.topSymbols.has(sym)) {
        return [{ key: "__other__", label: "Other" }];
      }
      return [{ key: sym, label: sym }];
    }
    default:
      return [{ key: "unknown", label: "Unknown" }];
  }
}

function sortDimensionEntries(dimKey, entriesMap) {
  const entries = [...entriesMap.values()];
  if (dimKey === "dte") {
    return entries.sort((a, b) => DTE_ORDER.indexOf(a.key) - DTE_ORDER.indexOf(b.key));
  }
  if (dimKey === "weekday") {
    return entries.sort((a, b) => WEEKDAY_ORDER.indexOf(a.key) - WEEKDAY_ORDER.indexOf(b.key));
  }
  if (dimKey === "hold") {
    return entries.sort((a, b) => HOLD_ORDER.indexOf(a.key) - HOLD_ORDER.indexOf(b.key));
  }
  if (dimKey === "vix") {
    return entries.sort((a, b) => {
      const ia = VIX_ORDER.indexOf(a.key);
      const ib = VIX_ORDER.indexOf(b.key);
      if (ia !== -1 && ib !== -1) return ia - ib;
      if (ia !== -1) return -1;
      if (ib !== -1) return 1;
      return a.key.localeCompare(b.key);
    });
  }
  return entries.sort((a, b) => {
    const aSpecial = a.key === "__other__" || a.key === "__untagged__" ? 1 : 0;
    const bSpecial = b.key === "__other__" || b.key === "__untagged__" ? 1 : 0;
    if (aSpecial !== bSpecial) return aSpecial - bSpecial;
    return b.count - a.count || a.label.localeCompare(b.label);
  });
}

function dedupeTrades(trades) {
  const seen = new Set();
  const out = [];
  for (const t of trades) {
    const id = t.trade_id ?? Symbol();
    if (seen.has(id)) continue;
    seen.add(id);
    out.push(t);
  }
  return out;
}

export function thinSampleLevel(n) {
  if (!n) return "empty";
  if (n < THIN_SAMPLE_CRITICAL) return "critical";
  if (n < THIN_SAMPLE_WARN) return "warn";
  return "ok";
}

function summarizeCellTrades(trades, metric) {
  const unique = dedupeTrades(trades).sort(
    (a, b) =>
      String(b.closed_at || "").localeCompare(String(a.closed_at || "")) ||
      String(a.trade_id || "").localeCompare(String(b.trade_id || ""))
  );
  const n = unique.length;
  if (!n) {
    return {
      n: 0,
      wins: 0,
      losses: 0,
      grossNet: 0,
      grossWin: 0,
      grossLoss: 0,
      expectancy: null,
      winRate: null,
      profitFactor: null,
      avgR: null,
      rSample: 0,
      metricValue: null,
      thinLevel: "empty",
      trades: [],
    };
  }

  let grossNet = 0;
  let wins = 0;
  let losses = 0;
  let grossWin = 0;
  let grossLoss = 0;
  let rSum = 0;
  let rSample = 0;

  for (const t of unique) {
    const p = Number(t.gross_pnl);
    grossNet += p;
    if (p > 0) {
      wins += 1;
      grossWin += p;
    } else if (p < 0) {
      losses += 1;
      grossLoss += Math.abs(p);
    }
    if (t.r_multiple !== null && t.r_multiple !== undefined && Number.isFinite(Number(t.r_multiple))) {
      rSum += Number(t.r_multiple);
      rSample += 1;
    }
  }

  const expectancy = grossNet / n;
  const winRate = wins / n;
  const profitFactor = grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : 0;
  const avgR = rSample ? rSum / rSample : null;

  let metricValue = null;
  if (metric === "expectancy") metricValue = expectancy;
  else if (metric === "gross_pnl") metricValue = Number(grossNet.toFixed(2));
  else if (metric === "win_rate") metricValue = winRate;
  else if (metric === "profit_factor") metricValue = profitFactor;
  else if (metric === "avg_r") metricValue = avgR;

  return {
    n,
    wins,
    losses,
    grossNet: Number(grossNet.toFixed(2)),
    grossWin: Number(grossWin.toFixed(2)),
    grossLoss: Number(grossLoss.toFixed(2)),
    expectancy,
    winRate,
    profitFactor,
    avgR,
    rSample,
    metricValue,
    thinLevel: thinSampleLevel(n),
    trades: unique,
  };
}

export function formatPivotMetric(metric, value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  if (metric === "expectancy" || metric === "gross_pnl") return formatMoney(value);
  if (metric === "win_rate") return formatPct(value, 0);
  if (metric === "profit_factor") return formatPf(value);
  if (metric === "avg_r") return formatR(value);
  return String(value);
}

export function metricTone(metric, value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "flat";
  if (metric === "win_rate") {
    if (value > 0.5) return "profit";
    if (value < 0.5) return "loss";
    return "flat";
  }
  if (metric === "profit_factor") {
    if (value === Infinity || value > 1) return "profit";
    if (value < 1) return "loss";
    return "flat";
  }
  if (value > 0) return "profit";
  if (value < 0) return "loss";
  return "flat";
}

export function metricIntensity(metric, value, scaleMax) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 0;
  if (metric === "win_rate") {
    return Math.min(Math.abs(value - 0.5) / 0.5, 1);
  }
  if (metric === "profit_factor") {
    if (value === Infinity) return 1;
    if (value >= 1) return Math.min((value - 1) / Math.max(scaleMax, 1), 1);
    return Math.min(1 - value, 1);
  }
  if (!scaleMax || scaleMax <= 0) return 0;
  return Math.min(Math.abs(value) / scaleMax, 1);
}

export function pivotCellKey(rowKey, colKey) {
  return JSON.stringify([String(rowKey), String(colKey)]);
}

export function buildPivotMatrix(
  trades,
  { rowDim = "strategy", colDim = "dte", metric = "expectancy", maxSymbols = 8 } = {}
) {
  const realised = trades.filter(isRealisedTrade);
  const context = {};
  if (rowDim === "symbol" || colDim === "symbol") {
    context.topSymbols = buildTopSymbolsSet(realised, maxSymbols);
  }

  const rowEntries = new Map();
  const colEntries = new Map();
  const cellBuckets = new Map();
  const rowTradeBuckets = new Map();
  const colTradeBuckets = new Map();

  for (const t of realised) {
    const rVals = dimensionValuesForTrade(t, rowDim, context);
    const cVals = dimensionValuesForTrade(t, colDim, context);

    for (const r of rVals) {
      const existing = rowEntries.get(r.key) || { key: r.key, label: r.label, count: 0 };
      existing.count += 1;
      rowEntries.set(r.key, existing);
      const rList = rowTradeBuckets.get(r.key) || [];
      rList.push(t);
      rowTradeBuckets.set(r.key, rList);
    }

    for (const c of cVals) {
      const existing = colEntries.get(c.key) || { key: c.key, label: c.label, count: 0 };
      existing.count += 1;
      colEntries.set(c.key, existing);
      const cList = colTradeBuckets.get(c.key) || [];
      cList.push(t);
      colTradeBuckets.set(c.key, cList);
    }

    for (const r of rVals) {
      for (const c of cVals) {
        const cellKey = pivotCellKey(r.key, c.key);
        const list = cellBuckets.get(cellKey) || [];
        list.push(t);
        cellBuckets.set(cellKey, list);
      }
    }
  }

  const rows = sortDimensionEntries(rowDim, rowEntries);
  const cols = sortDimensionEntries(colDim, colEntries);

  const cells = {};
  let scaleMax = 0;
  let nonEmptyCellCount = 0;
  let thinCriticalCount = 0;
  let thinWarnCount = 0;

  for (const r of rows) {
    for (const c of cols) {
      const cellKey = pivotCellKey(r.key, c.key);
      const rawTrades = cellBuckets.get(cellKey) || [];
      const summary = summarizeCellTrades(rawTrades, metric);
      cells[cellKey] = {
        cellKey,
        rowKey: r.key,
        rowLabel: r.label,
        colKey: c.key,
        colLabel: c.label,
        ...summary,
      };
      if (summary.n > 0) {
        nonEmptyCellCount += 1;
        if (summary.thinLevel === "critical") thinCriticalCount += 1;
        else if (summary.thinLevel === "warn") thinWarnCount += 1;

        const val = summary.metricValue;
        if (val !== null && Number.isFinite(val)) {
          if (metric === "profit_factor") {
            if (val > 1) scaleMax = Math.max(scaleMax, Math.min(val - 1, 4));
          } else if (metric !== "win_rate") {
            scaleMax = Math.max(scaleMax, Math.abs(val));
          }
        }
      }
    }
  }

  const rowTotals = {};
  for (const r of rows) {
    rowTotals[r.key] = summarizeCellTrades(rowTradeBuckets.get(r.key) || [], metric);
  }
  const colTotals = {};
  for (const c of cols) {
    colTotals[c.key] = summarizeCellTrades(colTradeBuckets.get(c.key) || [], metric);
  }
  const grandTotal = summarizeCellTrades(realised, metric);

  return {
    rowDim,
    colDim,
    metric,
    rows,
    cols,
    cells,
    rowTotals,
    colTotals,
    grandTotal,
    scaleMax,
    nonEmptyCellCount,
    thinCriticalCount,
    thinWarnCount,
    isMultiValued: rowDim === "tag" || colDim === "tag",
  };
}

export function cellGlobalFilterPatch(rowDim, rowKey, colDim, colKey) {
  const patch = {};
  const labels = [];

  const applyOne = (dim, key) => {
    if (!key) return;
    if (dim === "strategy" && key !== "unknown") {
      patch.strategy = key;
      labels.push(`Strategy: ${strategyLabel(key)}`);
    } else if (dim === "symbol" && key !== "__other__" && key !== "UNKNOWN") {
      patch.symbol = key;
      labels.push(`Symbol: ${key}`);
    } else if (dim === "dte") {
      patch.dte = key;
      labels.push(`DTE: ${DTE_LABELS[key] || key}`);
    } else if (dim === "vix") {
      patch.vix = key;
      labels.push(`VIX: ${key}`);
    } else if (dim === "tag" && key !== "__untagged__") {
      patch.q = key;
      labels.push(`Tag: ${key}`);
    }
  };

  applyOne(rowDim, rowKey);
  if (colDim !== rowDim) applyOne(colDim, colKey);

  return {
    patch,
    labels,
    supported: Object.keys(patch).length > 0,
  };
}
