import { dimensionValuesForTrade, PIVOT_DIMENSIONS } from "./pivot.js";
import { sortByCloseAsc } from "./risk.js";
import { computeSummary, TERMINAL_STATUSES } from "./state.js";

export const SIMULATOR_DIMENSIONS = PIVOT_DIMENSIONS.map(({ key, label }) => ({ key, label }));

function isRealisedTrade(trade) {
  return (
    TERMINAL_STATUSES.has(trade.status) &&
    trade.gross_pnl !== null &&
    trade.gross_pnl !== undefined &&
    Number.isFinite(Number(trade.gross_pnl))
  );
}

const DTE_ORDER = ["0-7", "8-21", "22-45", "46+", "unknown"];
const VIX_ORDER = ["<15", "15-20", "20-25", "25+", "UNKNOWN", "Unknown"];
const WEEKDAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Unknown"];
const HOLD_ORDER = ["0-1d", "2-5d", "6-14d", "15-30d", "31+d", "Unknown"];

function sortOptionEntries(dimKey, entries) {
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
      return a.label.localeCompare(b.label);
    });
  }
  return entries.sort((a, b) => {
    const aSpecial = a.key === "__untagged__" ? 1 : 0;
    const bSpecial = b.key === "__untagged__" ? 1 : 0;
    if (aSpecial !== bSpecial) return aSpecial - bSpecial;
    return b.count - a.count || a.label.localeCompare(b.label);
  });
}

export function discoverRuleOptions(trades, dimKey) {
  const realised = trades.filter(isRealisedTrade);
  const map = new Map();
  for (const t of realised) {
    const vals = dimensionValuesForTrade(t, dimKey);
    for (const v of vals) {
      const entry = map.get(v.key) || { key: v.key, label: v.label, count: 0 };
      entry.count += 1;
      map.set(v.key, entry);
    }
  }
  return sortOptionEntries(dimKey, [...map.values()]);
}

export function tradeMatchesRule(trade, rule) {
  if (!rule || !rule.dimension || rule.value === undefined || rule.value === null || rule.value === "") {
    return false;
  }
  const vals = dimensionValuesForTrade(trade, rule.dimension);
  return vals.some((v) => v.key === rule.value);
}

export function ruleLabel(rule) {
  const dimMeta = SIMULATOR_DIMENSIONS.find((d) => d.key === rule.dimension);
  const dimName = dimMeta ? dimMeta.label : rule.dimension;
  return `${dimName}: ${rule.label || rule.value}`;
}

export function simulateExclusionRules(trades, rules = []) {
  const realised = sortByCloseAsc(trades.filter(isRealisedTrade));

  const normalizedRules = (rules || []).map((r, idx) => ({
    id: r.id ?? `rule-${idx}`,
    dimension: r.dimension,
    value: r.value,
    label: r.label || r.value,
    enabled: r.enabled !== false,
  }));
  const activeRules = normalizedRules.filter((r) => r.enabled);

  const ruleMatchCounts = {};
  for (const r of normalizedRules) {
    ruleMatchCounts[r.id] = 0;
  }

  const keptTrades = [];
  const excludedTrades = [];
  const equityComparison = [];

  let actualCum = 0;
  let actualPeak = 0;
  let actualMaxDd = 0;
  let simCum = 0;
  let simPeak = 0;
  let simMaxDd = 0;

  for (let index = 0; index < realised.length; index += 1) {
    const trade = realised[index];
    const pnl = Number(trade.gross_pnl);

    for (const r of normalizedRules) {
      if (tradeMatchesRule(trade, r)) {
        ruleMatchCounts[r.id] += 1;
      }
    }

    const matchedActive = activeRules.filter((r) => tradeMatchesRule(trade, r));
    const excluded = matchedActive.length > 0;

    actualCum += pnl;
    if (actualCum > actualPeak) actualPeak = actualCum;
    const actualDd = actualCum - actualPeak;
    if (actualDd < actualMaxDd) actualMaxDd = actualDd;

    if (excluded) {
      excludedTrades.push({
        trade,
        matchedRules: matchedActive.map(ruleLabel),
      });
    } else {
      keptTrades.push(trade);
      simCum += pnl;
      if (simCum > simPeak) simPeak = simCum;
    }
    const simDd = simCum - simPeak;
    if (simDd < simMaxDd) simMaxDd = simDd;

    equityComparison.push({
      index,
      trade_id: trade.trade_id,
      symbol: trade.symbol,
      strategy_type: trade.strategy_type,
      closed_at: String(trade.closed_at || "").slice(0, 10),
      gross_pnl: pnl,
      excluded,
      matchedRules: matchedActive.map(ruleLabel),
      actualCum: Number(actualCum.toFixed(2)),
      actualDd: Number(actualDd.toFixed(2)),
      simCum: Number(simCum.toFixed(2)),
      simDd: Number(simDd.toFixed(2)),
    });
  }

  const actualSummary = {
    ...computeSummary(realised),
    grossNet: Number(actualCum.toFixed(2)),
    maxDd: Number(actualMaxDd.toFixed(2)),
  };
  const simulatedSummary = {
    ...computeSummary(keptTrades),
    grossNet: Number(simCum.toFixed(2)),
    maxDd: Number(simMaxDd.toFixed(2)),
  };

  const safeDiff = (a, b) => {
    if (a === null || a === undefined || b === null || b === undefined) return null;
    if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
    return Number((a - b).toFixed(6));
  };

  excludedTrades.sort(
    (a, b) =>
      String(b.trade.closed_at || "").localeCompare(String(a.trade.closed_at || "")) ||
      String(a.trade.trade_id || "").localeCompare(String(b.trade.trade_id || ""))
  );

  return {
    totalRealised: realised.length,
    keptCount: keptTrades.length,
    excludedCount: excludedTrades.length,
    activeRuleCount: activeRules.length,
    ruleMatchCounts,
    actualSummary,
    simulatedSummary,
    deltas: {
      grossNet: Number((simCum - actualCum).toFixed(2)),
      winRate: safeDiff(simulatedSummary.winRate, actualSummary.winRate),
      expectancy: safeDiff(simulatedSummary.expectancy, actualSummary.expectancy),
      pf: safeDiff(simulatedSummary.pf, actualSummary.pf),
      maxDd: Number((simMaxDd - actualMaxDd).toFixed(2)),
    },
    excludedTrades,
    equityComparison,
  };
}
