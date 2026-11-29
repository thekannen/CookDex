import test from "node:test";
import assert from "node:assert/strict";

import {
  MIN_INTERVAL_SECONDS, classicSchedules, intervalError, readLogFrom, runModeLabel,
} from "../src/pages/tasks/classicRuns.mjs";

test("runs that wrote to Mealie are never called a preview", () => {
  assert.deepEqual(runModeLabel({ task_id: "clean-recipes", status: "succeeded", options: { dry_run: true } }), { label: "Preview", live: false });
  assert.deepEqual(runModeLabel({ task_id: "clean-recipes", status: "succeeded", options: { dry_run: false } }), { label: "Applied changes", live: true });
  // An automation's mode is in its workflow, not in dry_run.
  const automation = { task_id: "workflow", status: "succeeded", options: { workflow: { mode: "apply" } } };
  assert.deepEqual(runModeLabel(automation), { label: "Applied changes", live: true });
  assert.equal(runModeLabel({ ...automation, options: { workflow: { mode: "preview" } } }).label, "Preview");
  assert.equal(runModeLabel({ ...automation, status: "running" }).label, "Applying changes");
  assert.equal(runModeLabel({ ...automation, status: "failed" }).label, "Live run");
  // Backups and restores have no preview: no mode label at all.
  assert.equal(runModeLabel({ task_id: "mealie-backup", status: "succeeded", options: {} }), null);
  assert.equal(runModeLabel({ task_id: "recipe-restore", status: "succeeded", options: { ids: ["a"] } }), null);
});

test("intervals under the server's 5-minute floor are refused before saving", () => {
  assert.equal(MIN_INTERVAL_SECONDS, 300);
  assert.equal(intervalError(299), "Run at most every 5 minutes.");
  assert.equal(intervalError(300), "");
  assert.equal(intervalError(0), "Interval schedules require a positive interval value.");
  assert.equal(intervalError(Number.NaN), "Interval schedules require a positive interval value.");
});

test("automation schedules stay off the classic list", () => {
  const schedules = [{ schedule_id: "1", task_id: "workflow" }, { schedule_id: "2", task_id: "clean-recipes" }];
  assert.deepEqual(classicSchedules(schedules).map((s) => s.schedule_id), ["2"]);
  assert.deepEqual(classicSchedules(undefined), []);
});

test("a long log is read whole, 200 KB at a time", async () => {
  const file = "a".repeat(450);
  const asked = [];
  const fetchChunk = async (offset) => {
    asked.push(offset);
    const content = file.slice(offset, offset + 200);
    return { content, size: offset + content.length, total: file.length };
  };
  const read = await readLogFrom(fetchChunk, 0);
  assert.equal(read.content, file);
  assert.equal(read.offset, 450);
  assert.deepEqual(asked, [0, 200, 400]);

  // A caught-up tail asks once and keeps its place.
  const again = await readLogFrom(fetchChunk, 450);
  assert.deepEqual(again, { content: "", offset: 450 });
});

test("a log with no file, or an old server without total, stops after one request", async () => {
  let calls = 0;
  const read = await readLogFrom(async (offset) => { calls += 1; return { content: "hi", size: offset + 2 }; }, 0);
  assert.deepEqual(read, { content: "hi", offset: 2 });
  assert.equal(calls, 1);
  const empty = await readLogFrom(async () => ({ content: "", size: 0, total: 0 }), 0);
  assert.deepEqual(empty, { content: "", offset: 0 });
});

test("the interval check reads the form the page keeps", async () => {
  const { scheduleIntervalError } = await import("../src/pages/tasks/classicRuns.mjs");
  const units = { seconds: 1, minutes: 60, hours: 3600 };
  assert.equal(scheduleIntervalError({ kind: "interval", intervalValue: "4", intervalUnit: "minutes" }, units), "Run at most every 5 minutes.");
  assert.equal(scheduleIntervalError({ kind: "interval", intervalValue: "30", intervalUnit: "minutes" }, units), "");
  assert.equal(scheduleIntervalError({ kind: "once", intervalValue: "1", intervalUnit: "seconds" }, units), "");
});

test("the log box says loading, empty or failed in plain words", async () => {
  const { logEmptyText } = await import("../src/pages/tasks/classicRuns.mjs");
  const done = { status: "succeeded" };
  assert.equal(logEmptyText(done, { status: "loading", error: "" }, false).text, "Loading…");
  assert.equal(logEmptyText(done, { status: "ready", error: "" }, false).text, "This run didn't write anything to its log.");
  assert.equal(logEmptyText({ status: "running" }, { status: "ready", error: "" }, true).text, "Nothing in the log yet…");
  assert.equal(logEmptyText({ status: "queued", waiting: { message: "Waiting for a backup" } }, { status: "loading", error: "" }, true).text, "Waiting for a backup…");
  assert.deepEqual(logEmptyText(done, { status: "error", error: "Run not found." }, false), { text: "Couldn't load this run's log: Run not found.", danger: true });
});
