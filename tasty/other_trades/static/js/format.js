export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function formatMoney(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const num = Number(value);
  const abs = Math.abs(num).toLocaleString("en-US", {
    minimumFractionDigits: Math.abs(num) < 100 && !Number.isInteger(num) ? 2 : 0,
    maximumFractionDigits: 2,
  });
  if (num > 0) return `+$${abs}`;
  if (num < 0) return `-$${abs}`;
  return "$0";
}

export function formatDollars(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const num = Math.abs(Number(value));
  return `$${num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatPct(ratio, digits = 1) {
  if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) return "—";
  return `${(Number(ratio) * 100).toFixed(digits)}%`;
}

export function formatR(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const num = Number(value);
  return `${num >= 0 ? "+" : ""}${num.toFixed(2)}R`;
}

export function formatPf(value) {
  if (value === null || value === undefined) return "—";
  if (value === Infinity) return "∞";
  return Number(value).toFixed(2);
}

export function pnlClass(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "flat";
  const num = Number(value);
  return num > 0 ? "profit" : num < 0 ? "loss" : "flat";
}

export function strategyLabel(strategyType) {
  if (!strategyType) return "Unknown";
  return String(strategyType)
    .replaceAll("-", " ")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export function dteBucket(dte) {
  if (dte === null || dte === undefined || Number.isNaN(Number(dte))) return "unknown";
  const n = Number(dte);
  if (n <= 7) return "0-7";
  if (n <= 21) return "8-21";
  if (n <= 45) return "22-45";
  return "46+";
}

export function formatShortDate(iso) {
  if (!iso) return "—";
  return String(iso).slice(0, 10);
}

export function closeLabel(trade) {
  if (trade.status === "EXPIRED" || trade.realised_pnl_source === "EXPIRED") return "Expired";
  if (trade.realised_pnl_source === "CASH_SETTLED") return "Cash settled";
  if (trade.realised_pnl_source === "FILL_RECONCILED") return "Closed by fill";
  if (trade.realised_pnl_source === "CSV_RECONCILED") return "Closed (CSV)";
  if (trade.realised_pnl_source === "PARTIAL_FILL_RECONCILED") return "Partially reconciled";
  return trade.realised_pnl_source === "UNKNOWN" ? "Close unconfirmed" : "Closed";
}

export function feeStatusLabel(status) {
  if (status === "verified") return "Fees verified";
  if (status === "fees_incomplete") return "Fees incomplete";
  return "Fees unverified";
}
