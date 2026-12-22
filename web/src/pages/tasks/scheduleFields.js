import { format as formatDate } from "date-fns";

import { parseIso } from "../../utils.jsx";

export const SCHEDULE_UNIT_SECONDS = { seconds: 1, minutes: 60, hours: 3600, days: 86400 };

export function splitIntervalSeconds(rawSeconds) {
  const seconds = Number(rawSeconds || 0);
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return { intervalValue: 1, intervalUnit: "hours" };
  }
  if (seconds % 86400 === 0) {
    return { intervalValue: Math.max(1, Math.floor(seconds / 86400)), intervalUnit: "days" };
  }
  if (seconds % 3600 === 0) {
    return { intervalValue: Math.max(1, Math.floor(seconds / 3600)), intervalUnit: "hours" };
  }
  if (seconds % 60 === 0) {
    return { intervalValue: Math.max(1, Math.floor(seconds / 60)), intervalUnit: "minutes" };
  }
  return { intervalValue: Math.max(1, Math.floor(seconds)), intervalUnit: "seconds" };
}

export function toDateTimeLocalValue(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(raw)) return raw;
  const parsed = parseIso(raw);
  if (!parsed) return raw.slice(0, 16);
  return formatDate(parsed, "yyyy-MM-dd'T'HH:mm");
}

export function localDatetimeToUTC(value) {
  const raw = String(value || "").trim();
  if (!raw) return undefined;
  const parsed = parseIso(raw);
  if (!parsed) return raw;
  return parsed.toISOString();
}
