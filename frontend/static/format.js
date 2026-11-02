// Formatting helpers. All server times are Unix epoch seconds (UTC); we format in
// America/New_York. Every helper tolerates null/undefined/NaN and returns an em dash
// placeholder rather than "null"/"NaN".

export const TZ = "America/New_York";
export const DASH = "—";

const timeFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: TZ, hour: "numeric", minute: "2-digit",
});
const timeSecFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: TZ, hour: "numeric", minute: "2-digit", second: "2-digit",
});
const dateTimeFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: TZ, month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
});
const dateFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: TZ, year: "numeric", month: "short", day: "numeric",
});

export function isNum(v) {
  return typeof v === "number" && Number.isFinite(v);
}

export function nowSec() {
  return Date.now() / 1000;
}

export function fmtTime(epoch) {
  return isNum(epoch) ? timeFmt.format(new Date(epoch * 1000)) : DASH;
}
export function fmtTimeSec(epoch) {
  return isNum(epoch) ? timeSecFmt.format(new Date(epoch * 1000)) : DASH;
}
export function fmtDateTime(epoch) {
  return isNum(epoch) ? dateTimeFmt.format(new Date(epoch * 1000)) : DASH;
}
export function fmtDate(epoch) {
  return isNum(epoch) ? dateFmt.format(new Date(epoch * 1000)) : DASH;
}

/** "in 2m 05s" / "3m ago" style relative time against the client clock. */
export function fmtRelative(epoch, now = nowSec()) {
  if (!isNum(epoch)) return DASH;
  const d = Math.round(epoch - now);
  const abs = Math.abs(d);
  const s = abs < 60 ? `${abs}s` : abs < 3600
    ? `${Math.floor(abs / 60)}m ${String(abs % 60).padStart(2, "0")}s`
    : `${Math.floor(abs / 3600)}h ${Math.floor((abs % 3600) / 60)}m`;
  return d >= 0 ? `in ${s}` : `${s} ago`;
}

/** Duration in seconds -> compact "1m 30s", "45s", "2h 03m". */
export function fmtDuration(sec) {
  if (!isNum(sec)) return DASH;
  const abs = Math.abs(Math.round(sec));
  if (abs < 60) return `${abs}s`;
  if (abs < 3600) {
    const m = Math.floor(abs / 60), s = abs % 60;
    return s ? `${m}m ${String(s).padStart(2, "0")}s` : `${m}m`;
  }
  const h = Math.floor(abs / 3600), m = Math.floor((abs % 3600) / 60);
  return `${h}h ${String(m).padStart(2, "0")}m`;
}

/** Signed delay: "+2m 10s" late, "-40s" early, "on time" for |d| < 30s. */
export function fmtDelay(sec, { zeroLabel = "on time" } = {}) {
  if (!isNum(sec)) return "unknown";
  if (Math.abs(sec) < 30) return zeroLabel;
  return (sec > 0 ? "+" : "−") + fmtDuration(sec);
}

/** Seconds -> "1.5 min" style for chart axes; integers under 60 stay as seconds. */
export function fmtSecShort(sec) {
  if (!isNum(sec)) return DASH;
  const a = Math.abs(sec);
  const sign = sec < 0 ? "−" : "";
  if (a < 90) return `${sign}${Math.round(a)}s`;
  const m = a / 60;
  const txt = Number.isInteger(+m.toFixed(1)) ? String(Math.round(m)) : m >= 10 ? String(Math.round(m)) : m.toFixed(1);
  return `${sign}${txt}m`;
}

export function fmtPct(x, digits = 0) {
  return isNum(x) ? `${(x * 100).toFixed(digits)}%` : DASH;
}

/** 1284 -> "1,284"; 12900 -> "12.9K"; 4.2e6 -> "4.2M" */
export function fmtCompact(n) {
  if (!isNum(n)) return DASH;
  const a = Math.abs(n);
  if (a < 10000) return n.toLocaleString("en-US");
  if (a < 1e6) return `${(n / 1e3).toFixed(1).replace(/\.0$/, "")}K`;
  if (a < 1e9) return `${(n / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
  return `${(n / 1e9).toFixed(1).replace(/\.0$/, "")}B`;
}

export function fmtInt(n) {
  return isNum(n) ? Math.round(n).toLocaleString("en-US") : DASH;
}

export function fmtBytes(b) {
  if (!isNum(b)) return DASH;
  if (b < 1024) return `${b} B`;
  if (b < 1024 ** 2) return `${(b / 1024).toFixed(0)} KB`;
  if (b < 1024 ** 3) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${(b / 1024 ** 3).toFixed(2)} GB`;
}

/** Horizon seconds -> "5 min" */
export function fmtHorizon(sec) {
  if (!isNum(sec)) return DASH;
  return sec < 60 ? `${sec}s` : `${Math.round(sec / 60)} min`;
}

export const STATUS_LABEL = {
  STOPPED_AT: "Stopped at",
  INCOMING_AT: "Arriving at",
  IN_TRANSIT_TO: "In transit to",
  UNKNOWN: "Heading to",
};

export const DIRECTION_LABEL = { N: "Northbound", S: "Southbound", E: "Eastbound", W: "Westbound" };

export function clamp(x, lo, hi) {
  return Math.min(hi, Math.max(lo, x));
}
