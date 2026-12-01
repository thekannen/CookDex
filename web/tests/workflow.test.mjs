import assert from "node:assert/strict";
import test from "node:test";

import { DAY, WEEK, choiceFromTrigger, describeTrigger, describeWorkflow, everyChoices, savedTrigger, stepNote, stepsFromLog, triggerFromChoice } from "../src/features/automations/workflow.mjs";

const titles = { "health-check": "Check library health", "clean-recipes": "Clean up the recipe list", "mealie-backup": "Back up Mealie" };
const jobTitle = (id) => titles[id] || id;

test("weekly and daily choices round-trip through a stored calendar trigger", () => {
  const weekly = triggerFromChoice({ every: "week", time: "08:30", weekday: 0 });
  assert.equal(weekly.type, "calendar");
  assert.equal(weekly.every, "week");
  assert.ok(weekly.timezone);
  assert.deepEqual(choiceFromTrigger(weekly), { every: "week", time: "08:30", weekday: 0, hours: 6, date: "" });
  const daily = triggerFromChoice({ every: "day", time: "03:00" });
  assert.equal(daily.every, "day");
  assert.equal(choiceFromTrigger(daily).every, "day");
  assert.deepEqual(triggerFromChoice({ every: "manual" }), { type: "manual" });
  assert.match(describeTrigger({ type: "calendar", every: "week", time: "08:00", weekday: 0 }), /^Every Sunday at 8:00/);
});

test("converted schedules without hints read from start_at", () => {
  const start = new Date(2030, 0, 6, 7, 15);
  const choice = choiceFromTrigger({ type: "interval", seconds: WEEK, start_at: start.toISOString() });
  assert.equal(choice.every, "week");
  assert.equal(choice.time, "07:15");
  assert.equal(choice.weekday, 0);
  assert.equal(choiceFromTrigger({ type: "interval", seconds: 6 * 3600 }).hours, 6);
});

test("triggers read like a person would say them", () => {
  assert.equal(describeTrigger({ type: "manual" }), "Only when you run it");
  assert.match(describeTrigger({ type: "interval", seconds: WEEK, time: "08:00", weekday: 0 }), /^Every Sunday at 8:00/);
  assert.equal(describeTrigger({ type: "interval", seconds: 3600 }), "Every hour");
});

test("the whole automation is one sentence", () => {
  const sentence = describeWorkflow(
    { trigger: { type: "manual" }, mode: "preview", steps: [{ task_id: "health-check" }, { task_id: "clean-recipes" }] },
    jobTitle
  );
  assert.equal(sentence, "When you run it: check library health, then clean up the recipe list. Preview only: nothing changes until you review it.");
  const apply = describeWorkflow({ trigger: { type: "manual" }, mode: "apply", backup_first: true, steps: [{ task_id: "clean-recipes" }] }, jobTitle);
  assert.match(apply, /Changes are applied, after a backup\.$/);
});

test("step notes summarize the dials", () => {
  assert.equal(stepNote({ task_id: "tag-categorize", options: { method: "rules" } }), "rules only");
  assert.equal(stepNote({ task_id: "clean-recipes", options: { run_names: false } }), "skips names");
  assert.equal(stepNote({ task_id: "health-check", options: {} }), "");
});

test("step progress comes from the run log", () => {
  const log = [
    '[step] {"index": 1, "total": 2, "task_id": "health-check", "title": "Health Check"}',
    "[done] Step 1: Health Check",
    '[step] {"index": 2, "total": 2, "task_id": "clean-recipes", "title": "Clean Recipe Library"}',
    "[error] Step 2 (Clean Recipe Library) didn't finish (exit 1).",
  ].join("\n");
  const { steps } = stepsFromLog(log);
  assert.deepEqual(steps.map((s) => s.status), ["done", "failed"]);
});

test("a step can be named after its main dial", async () => {
  const { stepTitle } = await import("../src/features/automations/workflow.mjs");
  assert.equal(stepTitle({ task_id: "cleanup-duplicates", options: { target: "taxonomy" } }, jobTitle), "Merge duplicate tags and categories");
  assert.equal(stepTitle({ task_id: "health-check", options: {} }, jobTitle), "Check library health");
  const backup = describeWorkflow({ trigger: { type: "manual" }, mode: "apply", backup_first: false, steps: [{ task_id: "mealie-backup" }] }, jobTitle);
  assert.equal(backup, "When you run it: back up Mealie.");
});

test("a cap of 0 reads as no limit, not up to 0", () => {
  assert.equal(stepNote({ task_id: "recipe-dredger", options: { max_total: 25 } }), "up to 25");
  assert.equal(stepNote({ task_id: "recipe-dredger", options: { max_total: "0" } }), "no limit");
  assert.equal(stepNote({ task_id: "recipe-dredger", options: { max_total: 0 } }), "no limit");
  assert.equal(stepNote({ task_id: "recipe-dredger", options: {} }), "");
});

test("an interval reads as what actually runs", () => {
  const start_at = "2030-01-06T08:00:00Z";
  const read = (seconds) => describeTrigger({ type: "interval", seconds, start_at });
  assert.equal(read(300), "Every 5 minutes");
  assert.equal(read(1800), "Every 30 minutes");
  assert.equal(read(3600), "Every hour");
  assert.equal(read(5400), "Every 90 minutes");
  assert.equal(read(21600), "Every 6 hours");
  assert.equal(read(2 * DAY), "Every 2 days");
  assert.match(read(DAY), /^Every day at /);
  assert.match(read(WEEK), /^Every Sunday at /);
});

test("opening and saving an automation keeps an interval the form doesn't offer", () => {
  for (const seconds of [300, 5400, 2 * DAY]) {
    const original = { type: "interval", seconds, start_at: "2026-11-28T09:00:00Z" };
    const initial = choiceFromTrigger(original);
    assert.equal(initial.every, "kept");
    assert.equal(everyChoices(initial)[0].value, "kept");
    assert.deepEqual(savedTrigger(initial, initial, original), original);
    // Trying another choice, then going back to the kept one, keeps it too.
    assert.deepEqual(savedTrigger({ ...initial, every: "hours", hours: 2 }, initial, original).seconds, 7200);
    assert.deepEqual(savedTrigger({ ...initial, weekday: 3 }, initial, original), original);
  }
  assert.equal(everyChoices(choiceFromTrigger({ type: "interval", seconds: 300 }))[0].label, "Keep every 5 minutes");
  assert.equal(everyChoices(choiceFromTrigger({ type: "interval", seconds: 6 * 3600 }))[0].value, "manual");
});

test("an untouched timing is saved as it was; a changed one starts afresh", () => {
  const hourly = { type: "interval", seconds: 3 * 3600, start_at: "2026-11-28T09:00:00Z" };
  const initial = choiceFromTrigger(hourly);
  assert.deepEqual(savedTrigger(initial, initial, hourly), hourly);
  const changed = savedTrigger({ ...initial, hours: 4 }, initial, hourly);
  assert.equal(changed.seconds, 4 * 3600);
  assert.notEqual(changed.start_at, hourly.start_at);
  const weekly = { type: "calendar", every: "week", time: "08:00", weekday: 0, timezone: "America/Chicago" };
  assert.deepEqual(savedTrigger(choiceFromTrigger(weekly), choiceFromTrigger(weekly), weekly), weekly);
  // A new automation has nothing to keep.
  assert.equal(savedTrigger(initial, initial, null).seconds, 3 * 3600);
});
