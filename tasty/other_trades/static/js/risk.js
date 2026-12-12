import { TERMINAL_STATUSES } from "./state.js";

export const ACTIVE_OPEN_STATUSES = new Set(["OPEN", "ADJUSTED", "REVIEW"]);
export const EXCLUDED_OPEN_MARKERS = new Set(["[POSSIBLE-ADJUSTMENT]", "[ADJ-PNL-UNKNOWN]"]);

function isRealised(trade) {
  return (
    TERMINAL_STATUSES.has(trade.status) &&
    trade.gross_pnl !== null &&
    trade.gross_pnl !== undefined &&
    Number.isFinite(Number(trade.gross_pnl))
  );
}

export function isActiveOpenTrade(trade) {
  if (!trade || !ACTIVE_OPEN_STATUSES.has(trade.status)) return false;
  const tags = Array.isArray(trade.tags) ? trade.tags : [];
  return !tags.some((tag) => EXCLUDED_OPEN_MARKERS.has(String(tag).trim()));
}

function medianOf(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

export function parseTimestampInfo(raw) {
  if (!raw) return null;
  const str = String(raw).trim();
  if (!str) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(str)) {
    const ms = Date.parse(`${str}T00:00:00Z`);
    if (!Number.isFinite(ms)) return null;
    return { ms, isDateOnly: true, dateIso: str };
  }
  const hasTz = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(str);
  const normalized = str.includes("T") ? (hasTz ? str : `${str}Z`) : str.replace(" ", "T") + (hasTz ? "" : "Z");
  const ms = Date.parse(normalized);
  if (!Number.isFinite(ms)) return null;
  return { ms, isDateOnly: false, dateIso: new Date(ms).toISOString().slice(0, 10) };
}

function daysBetweenIso(startIso, endIso) {
  if (!startIso || !endIso) return 0;
  const a = Date.parse(`${String(startIso).slice(0, 10)}T00:00:00Z`);
  const b = Date.parse(`${String(endIso).slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.max(0, Math.round((b - a) / 86_400_000));
}

function maxIsoDate(...dates) {
  const valid = dates.filter((d) => typeof d === "string" && /^\d{4}-\d{2}-\d{2}$/.test(d));
  if (!valid.length) return null;
  return valid.sort()[valid.length - 1];
}

function compareTimestampInfo(a, b) {
  if (!a && !b) return 0;
  if (!a) return 1;
  if (!b) return -1;
  if (a.dateIso !== b.dateIso) return a.dateIso.localeCompare(b.dateIso);
  if (a.isDateOnly !== b.isDateOnly) return a.isDateOnly ? 1 : -1;
  return a.ms - b.ms;
}

export function sortByCloseAsc(trades) {
  return [...trades].sort((a, b) => {
    const closeCmp = compareTimestampInfo(parseTimestampInfo(a.closed_at), parseTimestampInfo(b.closed_at));
    if (closeCmp !== 0) return closeCmp;
    const openCmp = compareTimestampInfo(parseTimestampInfo(a.opened_at), parseTimestampInfo(b.opened_at));
    if (openCmp !== 0) return openCmp;
    return String(a.trade_id).localeCompare(String(b.trade_id));
  });
}

export function expiryWeekBucket(expiration) {
  if (!expiration) return { key: "unknown", label: "Unknown" };
  const iso = String(expiration).slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return { key: "unknown", label: "Unknown" };
  const dt = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(dt.getTime())) return { key: "unknown", label: "Unknown" };
  const dayOffset = (dt.getUTCDay() + 6) % 7; // Monday = 0
  const monday = new Date(Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate() - dayOffset));
  const key = monday.toISOString().slice(0, 10);
  return { key, label: `Wk ${key}` };
}

export function biasLabel(bias) {
  const key = String(bias || "unknown").toLowerCase();
  if (key === "bullish") return "Bullish";
  if (key === "bearish") return "Bearish";
  if (key === "neutral") return "Neutral";
  return "Unknown";
}

function summarizeRollGroup(trades) {
  let grossNet = 0;
  let wins = 0;
  let losses = 0;
  let holdSum = 0;
  let holdCount = 0;
  let totalRollEvents = 0;
  let adjPnlSum = 0;
  let adjPnlTradeCount = 0;
  let knownAdjustmentEventCount = 0;

  for (const t of trades) {
    const pnl = Number(t.gross_pnl);
    grossNet += pnl;
    if (pnl > 0) wins += 1;
    else if (pnl < 0) losses += 1;
    if (t.hold_days !== null && t.hold_days !== undefined && Number.isFinite(Number(t.hold_days))) {
      holdSum += Number(t.hold_days);
      holdCount += 1;
    }
    const rollCount = Math.max(0, Number(t.roll_count || 0));
    totalRollEvents += rollCount;
    if (t.adjustment_pnl !== null && t.adjustment_pnl !== undefined && Number.isFinite(Number(t.adjustment_pnl))) {
      adjPnlSum += Number(t.adjustment_pnl);
      adjPnlTradeCount += 1;
      const knownEvents =
        t.adjustment_pnl_known_count !== null && t.adjustment_pnl_known_count !== undefined
          ? Math.max(0, Number(t.adjustment_pnl_known_count))
          : Math.max(1, rollCount);
      knownAdjustmentEventCount += knownEvents;
    }
  }

  const count = trades.length;
  return {
    count,
    wins,
    losses,
    grossNet: Number(grossNet.toFixed(2)),
    winRate: count ? wins / count : null,
    avgPnl: count ? Number((grossNet / count).toFixed(2)) : null,
    avgHoldDays: holdCount ? holdSum / holdCount : null,
    totalRollEvents,
    knownAdjustmentPnlCount: adjPnlTradeCount,
    knownAdjustmentEventCount,
    totalAdjustmentPnl: adjPnlTradeCount ? Number(adjPnlSum.toFixed(2)) : null,
    avgPnlPerAdjustment:
      knownAdjustmentEventCount > 0 ? Number((adjPnlSum / knownAdjustmentEventCount).toFixed(2)) : null,
  };
}

export function computeRollChainComparison(trades) {
  const realised = trades.filter(isRealised);
  const rolledList = realised.filter((t) => Boolean(t.is_rolled));
  const nonRolledList = realised.filter((t) => !t.is_rolled);
  const nonRolledLossList = nonRolledList.filter((t) => Number(t.gross_pnl) < 0);

  const rolledTrades = sortByCloseAsc(rolledList)
    .reverse()
    .map((t) => {
      const rollCount = Math.max(0, Number(t.roll_count || 0));
      const hasAdjPnl =
        t.adjustment_pnl !== null && t.adjustment_pnl !== undefined && Number.isFinite(Number(t.adjustment_pnl));
      const knownCount =
        t.adjustment_pnl_known_count !== null && t.adjustment_pnl_known_count !== undefined
          ? Math.max(0, Number(t.adjustment_pnl_known_count))
          : hasAdjPnl
            ? Math.max(1, rollCount)
            : 0;
      return {
        trade_id: t.trade_id,
        symbol: t.symbol,
        strategy_type: t.strategy_type,
        closed_at: parseTimestampInfo(t.closed_at)?.dateIso || String(t.closed_at || "").slice(0, 10),
        gross_pnl: Number(t.gross_pnl),
        roll_count: rollCount,
        adjustment_pnl: hasAdjPnl ? Number(t.adjustment_pnl) : null,
        adjustment_pnl_known_count: knownCount,
        hold_days: t.hold_days ?? null,
        status: t.status,
      };
    });

  return {
    totalRealised: realised.length,
    rolled: summarizeRollGroup(rolledList),
    nonRolled: summarizeRollGroup(nonRolledList),
    nonRolledLosses: summarizeRollGroup(nonRolledLossList),
    rolledTrades,
  };
}

export function computeRollingExpectancy(trades, { targetWindow = 30, minTrades = 5 } = {}) {
  const ordered = sortByCloseAsc(trades.filter(isRealised));
  const totalClosed = ordered.length;
  if (totalClosed < minTrades) {
    return {
      sufficient: false,
      targetWindow,
      minTrades,
      windowSize: 0,
      isAdaptive: false,
      totalClosed,
      latestExpectancy: null,
      latestWinRate: null,
      points: [],
    };
  }

  const windowSize =
    totalClosed >= targetWindow
      ? targetWindow
      : Math.max(minTrades, Math.floor(totalClosed / 2));
  const isAdaptive = windowSize < targetWindow;

  const points = [];
  for (let i = windowSize - 1; i < totalClosed; i += 1) {
    const slice = ordered.slice(i - windowSize + 1, i + 1);
    let sumPnl = 0;
    let wins = 0;
    for (const s of slice) {
      const p = Number(s.gross_pnl);
      sumPnl += p;
      if (p > 0) wins += 1;
    }
    const trade = ordered[i];
    points.push({
      index: points.length,
      tradeNum: i + 1,
      trade_id: trade.trade_id,
      symbol: trade.symbol,
      strategy_type: trade.strategy_type,
      closed_at: parseTimestampInfo(trade.closed_at)?.dateIso || String(trade.closed_at || "").slice(0, 10),
      gross_pnl: Number(trade.gross_pnl),
      windowGrossNet: Number(sumPnl.toFixed(2)),
      expectancy: Number((sumPnl / windowSize).toFixed(2)),
      winRate: wins / windowSize,
    });
  }

  const latest = points[points.length - 1];
  return {
    sufficient: true,
    targetWindow,
    minTrades,
    windowSize,
    isAdaptive,
    totalClosed,
    latestExpectancy: latest ? latest.expectancy : null,
    latestWinRate: latest ? latest.winRate : null,
    points,
  };
}

export function computePostLossSizing(entries, priorPool = entries) {
  const closedOrdered = sortByCloseAsc(
    (priorPool || []).filter((t) => isRealised(t) && parseTimestampInfo(t.closed_at) !== null)
  ).map((trade) => ({ trade, closeInfo: parseTimestampInfo(trade.closed_at) }));

  const afterLossRisks = [];
  const afterWinRisks = [];

  for (const t of entries || []) {
    if (Array.isArray(t.tags) && t.tags.some((tag) => EXCLUDED_OPEN_MARKERS.has(String(tag).trim()))) continue;
    if (t.max_risk === null || t.max_risk === undefined) continue;
    const risk = Number(t.max_risk);
    if (!Number.isFinite(risk) || risk <= 0) continue;
    const openInfo = parseTimestampInfo(t.opened_at);
    if (!openInfo) continue;

    let prev = null;
    for (let i = closedOrdered.length - 1; i >= 0; i -= 1) {
      const { trade: cand, closeInfo } = closedOrdered[i];
      if (cand.trade_id === t.trade_id) continue;
      // Full timestamps compare exact UTC instant; if either is date-only, require strictly earlier calendar day.
      const isPrior =
        !closeInfo.isDateOnly && !openInfo.isDateOnly
          ? closeInfo.ms <= openInfo.ms
          : closeInfo.dateIso < openInfo.dateIso;
      if (isPrior) {
        prev = cand;
        break;
      }
    }
    if (!prev) continue;
    const prevPnl = Number(prev.gross_pnl);
    if (prevPnl < 0) afterLossRisks.push(risk);
    else if (prevPnl > 0) afterWinRisks.push(risk);
  }

  const summarize = (arr) => ({
    n: arr.length,
    avgRisk: arr.length ? Number((arr.reduce((a, b) => a + b, 0) / arr.length).toFixed(2)) : null,
    medianRisk: arr.length ? Number(medianOf(arr).toFixed(2)) : null,
  });

  const afterLoss = summarize(afterLossRisks);
  const afterWin = summarize(afterWinRisks);
  const deltaRisk =
    afterLoss.avgRisk !== null && afterWin.avgRisk !== null
      ? Number((afterLoss.avgRisk - afterWin.avgRisk).toFixed(2))
      : null;
  const ratio =
    afterLoss.avgRisk !== null && afterWin.avgRisk !== null && afterWin.avgRisk > 0
      ? Number((afterLoss.avgRisk / afterWin.avgRisk).toFixed(2))
      : null;

  return {
    afterLoss,
    afterWin,
    deltaRisk,
    ratio,
    totalPaired: afterLoss.n + afterWin.n,
    referenceScope: priorPool === entries ? "cohort" : "account",
  };
}

export function computeEntryHourBreakdown(trades) {
  const realised = trades.filter(isRealised);
  const byHour = new Map();
  let sample = 0;
  let unknownCount = 0;

  for (const t of realised) {
    const raw = t.entry_hour_utc;
    if (raw === null || raw === undefined || !Number.isInteger(Number(raw))) {
      unknownCount += 1;
      continue;
    }
    const hour = Number(raw);
    if (hour < 0 || hour > 23) {
      unknownCount += 1;
      continue;
    }
    sample += 1;
    const entry = byHour.get(hour) || { hour, n: 0, wins: 0, losses: 0, grossNet: 0 };
    const pnl = Number(t.gross_pnl);
    entry.n += 1;
    entry.grossNet += pnl;
    if (pnl > 0) entry.wins += 1;
    else if (pnl < 0) entry.losses += 1;
    byHour.set(hour, entry);
  }

  const hours = [...byHour.values()]
    .sort((a, b) => a.hour - b.hour)
    .map((e) => ({
      hour: e.hour,
      label: `${String(e.hour).padStart(2, "0")}:00`,
      n: e.n,
      wins: e.wins,
      losses: e.losses,
      winRate: e.n ? e.wins / e.n : null,
      grossNet: Number(e.grossNet.toFixed(2)),
      avgPnl: e.n ? Number((e.grossNet / e.n).toFixed(2)) : null,
    }));

  return { sample, unknownCount, eligible: realised.length, hours };
}

export function computeDrawdownAndNlvSeries(trades, snapshots = [], { asOfDate = null } = {}) {
  const ordered = sortByCloseAsc(trades.filter(isRealised));

  let cum = 0;
  let peak = 0;
  let peakDate = null;
  let inDrawdown = false;
  let ddStartDate = null;
  let maxDd = 0;
  let maxDdDate = null;
  let longestDdDays = 0;
  let lastTradeDate = null;

  const dailyPnlMap = new Map();
  for (const t of ordered) {
    const day = parseTimestampInfo(t.closed_at)?.dateIso || null;
    cum = Number((cum + Number(t.gross_pnl)).toFixed(2));
    if (day) {
      lastTradeDate = day;
      dailyPnlMap.set(day, cum);
    }

    if (cum >= peak) {
      if (inDrawdown && ddStartDate && day) {
        const dur = daysBetweenIso(ddStartDate, day);
        if (dur > longestDdDays) longestDdDays = dur;
      }
      peak = cum;
      peakDate = day || peakDate;
      inDrawdown = false;
      ddStartDate = null;
    } else {
      const dd = Number((cum - peak).toFixed(2));
      if (!inDrawdown) {
        inDrawdown = true;
        ddStartDate = peakDate || day;
      }
      if (dd < maxDd) {
        maxDd = dd;
        maxDdDate = day || null;
      }
      if (ddStartDate && day) {
        const dur = daysBetweenIso(ddStartDate, day);
        if (dur > longestDdDays) longestDdDays = dur;
      }
    }
  }

  const dailyPnl = [...dailyPnlMap.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([date, cumPnl]) => ({ date, cumPnl }));

  const nlvPoints = (snapshots || [])
    .filter(
      (s) =>
        s &&
        s.snapshot_date &&
        s.net_liquidating_value !== null &&
        s.net_liquidating_value !== undefined &&
        Number.isFinite(Number(s.net_liquidating_value))
    )
    .map((s) => ({
      date: String(s.snapshot_date).slice(0, 10),
      nlv: Number(s.net_liquidating_value),
    }))
    .sort((a, b) => a.date.localeCompare(b.date));

  const firstNlv = nlvPoints.length ? nlvPoints[0].nlv : null;
  const latestNlv = nlvPoints.length ? nlvPoints[nlvPoints.length - 1].nlv : null;
  const latestNlvDate = nlvPoints.length ? nlvPoints[nlvPoints.length - 1].date : null;
  const nlvDelta = nlvPoints.length >= 2 ? Number((latestNlv - firstNlv).toFixed(2)) : null;

  const reportingDate = maxIsoDate(asOfDate, lastTradeDate, latestNlvDate);
  const currentDd = Number((cum - peak).toFixed(2));
  const isRecovered = currentDd >= 0;
  let currentDdDays = 0;
  if (!isRecovered && ddStartDate && reportingDate) {
    currentDdDays = daysBetweenIso(ddStartDate, reportingDate);
    if (currentDdDays > longestDdDays) longestDdDays = currentDdDays;
  }

  return {
    realisedCount: ordered.length,
    cumRealisedPnl: cum,
    maxDd,
    maxDdDate,
    longestDdDays,
    currentDd,
    currentDdDays,
    reportingDate,
    isRecovered,
    hasNlv: nlvPoints.length > 0,
    firstNlv,
    latestNlv,
    latestNlvDate,
    nlvDelta,
    dailyPnl,
    nlvPoints,
  };
}

function buildExposureGroup(openTrades, keyFn, totalKnownRisk, latestNlv) {
  const map = new Map();
  for (const t of openTrades) {
    const { key, label } = keyFn(t);
    const entry = map.get(key) || { key, label, count: 0, knownRisk: 0, unknownRiskCount: 0 };
    entry.count += 1;
    const risk = t.max_risk !== null && t.max_risk !== undefined ? Number(t.max_risk) : null;
    if (risk !== null && Number.isFinite(risk) && risk > 0) {
      entry.knownRisk += risk;
    } else {
      entry.unknownRiskCount += 1;
    }
    map.set(key, entry);
  }

  return [...map.values()]
    .map((e) => ({
      ...e,
      knownRisk: Number(e.knownRisk.toFixed(2)),
      shareOfOpenRisk: totalKnownRisk > 0 ? e.knownRisk / totalKnownRisk : 0,
      pctOfNlv: latestNlv && latestNlv > 0 ? e.knownRisk / latestNlv : null,
    }))
    .sort((a, b) => b.knownRisk - a.knownRisk || b.count - a.count || a.key.localeCompare(b.key));
}

export function computeOpenExposureConcentration(trades, latestNlv = null) {
  const open = (trades || []).filter(isActiveOpenTrade);
  let knownRiskCount = 0;
  let unknownRiskCount = 0;
  let totalKnownRisk = 0;

  for (const t of open) {
    const risk = t.max_risk !== null && t.max_risk !== undefined ? Number(t.max_risk) : null;
    if (risk !== null && Number.isFinite(risk) && risk > 0) {
      knownRiskCount += 1;
      totalKnownRisk += risk;
    } else {
      unknownRiskCount += 1;
    }
  }
  totalKnownRisk = Number(totalKnownRisk.toFixed(2));
  const validNlv =
    latestNlv !== null && latestNlv !== undefined && Number.isFinite(Number(latestNlv)) && Number(latestNlv) > 0
      ? Number(latestNlv)
      : null;

  const bySymbol = buildExposureGroup(
    open,
    (t) => {
      const sym = String(t.symbol || "UNKNOWN").toUpperCase();
      return { key: sym, label: sym };
    },
    totalKnownRisk,
    validNlv
  );

  const byExpiryWeek = buildExposureGroup(
    open,
    (t) => expiryWeekBucket(t.expiration),
    totalKnownRisk,
    validNlv
  );

  const byDirectionalBias = buildExposureGroup(
    open,
    (t) => {
      const key = String(t.directional_bias || "unknown").toLowerCase();
      return { key, label: biasLabel(key) };
    },
    totalKnownRisk,
    validNlv
  );

  const openTrades = [...open]
    .sort((a, b) => {
      const ra = a.max_risk !== null && a.max_risk !== undefined ? Number(a.max_risk) : -1;
      const rb = b.max_risk !== null && b.max_risk !== undefined ? Number(b.max_risk) : -1;
      if (rb !== ra) return rb - ra;
      return (
        String(a.expiration || "").localeCompare(String(b.expiration || "")) ||
        String(a.trade_id).localeCompare(String(b.trade_id))
      );
    })
    .map((t) => {
      const risk =
        t.max_risk !== null && t.max_risk !== undefined && Number.isFinite(Number(t.max_risk)) && Number(t.max_risk) > 0
          ? Number(t.max_risk)
          : null;
      return {
        trade_id: t.trade_id,
        symbol: t.symbol,
        strategy_type: t.strategy_type,
        status: t.status,
        expiration: t.expiration || "",
        expiryWeek: expiryWeekBucket(t.expiration).label,
        directional_bias: String(t.directional_bias || "unknown").toLowerCase(),
        max_risk: risk,
        pctOfNlv: risk !== null && validNlv ? risk / validNlv : null,
      };
    });

  return {
    openCount: open.length,
    knownRiskCount,
    unknownRiskCount,
    totalKnownRisk,
    latestNlv: validNlv,
    totalRiskPctNlv: validNlv ? totalKnownRisk / validNlv : null,
    bySymbol,
    byExpiryWeek,
    byDirectionalBias,
    openTrades,
  };
}
