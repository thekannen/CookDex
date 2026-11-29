// Small rules for the classic Tasks page, kept apart so they can be tested
// without a browser.

import { hasPreviewMode, isPreview, runKind } from "../../features/activity/story.mjs";

// The server runs a schedule at most this often (src/cookdex/webui_server/
// scheduler.py; it answers 422 otherwise). Checked here so the form says so first.
export const MIN_INTERVAL_SECONDS = 5 * 60;

/** Why an interval can't be saved, or "" when it can. */
export function intervalError(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "Interval schedules require a positive interval value.";
  if (value < MIN_INTERVAL_SECONDS) return "Run at most every 5 minutes.";
  return "";
}

/** A schedule form's interval in seconds. */
export function intervalSeconds(form, unitSeconds) {
  return Number(form.intervalValue) * (unitSeconds[form.intervalUnit] || 1);
}

/** The interval problem with a schedule form, or "" (once schedules have none). */
export function scheduleIntervalError(form, unitSeconds) {
  return form?.kind === "interval" ? intervalError(intervalSeconds(form, unitSeconds)) : "";
}

/**
 * The run's mode for the activity table: { label, live }, or null for jobs
 * that have no preview (backups, restores). Uses the same words as Activity:
 * "Preview", "Applying changes", "Applied changes" or "Live run".
 */
export function runModeLabel(run) {
  if (!hasPreviewMode(run)) return null;
  return { label: runKind(run).split(" · ")[0], live: !isPreview(run) };
}

/**
 * Schedules the classic page manages. An automation's schedule (task
 * "workflow") belongs to Automations; changing it here would leave the
 * automation "On" with nothing scheduled.
 */
export function classicSchedules(schedules) {
  return (schedules || []).filter((schedule) => schedule?.task_id !== "workflow");
}

/**
 * Read a run's log from `offset` until caught up. The server sends up to
 * 200 KB at a time, with `size` as the next offset and `total` as the file's
 * size, so a long log takes several requests. `fetchChunk(offset)` returns
 * that payload. Resolves { content, offset }.
 */
export async function readLogFrom(fetchChunk, offset = 0, { maxRequests = 50 } = {}) {
  let content = "";
  let next = offset;
  for (let i = 0; i < maxRequests; i += 1) {
    const data = (await fetchChunk(next)) || {};
    const chunk = String(data.content || "");
    content += chunk;
    const size = Number(data.size);
    if (Number.isFinite(size) && size > next) next = size;
    const total = Number(data.total);
    if (!chunk || !Number.isFinite(total) || next >= total) break;
  }
  return { content, offset: next };
}

/**
 * What the log box says while it has no text: { text, danger }. `log` is
 * { status: "loading" | "ready" | "error", error }.
 */
export function logEmptyText(run, log, live) {
  if (log.status === "error") return { text: `Couldn't load this run's log: ${log.error}`, danger: true };
  if (run?.status === "queued") return { text: `${run.waiting?.message || "Waiting to start"}\u2026`, danger: false };
  if (log.status === "loading") return { text: "Loading\u2026", danger: false };
  if (live) return { text: "Nothing in the log yet\u2026", danger: false };
  return { text: "This run didn't write anything to its log.", danger: false };
}
