import assert from "node:assert/strict";
import test from "node:test";

import { groupJobs, jobInfo, needsOwnerApproval } from "../src/features/tools/catalog.mjs";

const ids = (groups) => groups.flatMap((goal) => goal.jobs.map((job) => job.task.task_id));

test("Tools leaves out jobs the server hides", () => {
  const tasks = [
    { task_id: "clean-recipes", options: [] },
    { task_id: "workflow", title: "Automation", hidden: true, options: [] },
    { task_id: "recipe-restore", title: "Restore Deleted Recipes", hidden: true, options: [] },
    { task_id: "mealie-backup", options: [] },
  ];
  assert.deepEqual(ids(groupJobs(tasks)).sort(), ["clean-recipes", "mealie-backup"]);
});

test("Jobs other pages run stay off Tools even when the server lists them", () => {
  const tasks = [{ task_id: "organize-apply", options: [] }, { task_id: "data-maintenance", options: [] }];
  assert.deepEqual(groupJobs(tasks), []);
});

test("an editor without approval can't run or schedule a backup", () => {
  const backup = jobInfo({ task_id: "mealie-backup", title: "Back up", options: [] });
  assert.equal(needsOwnerApproval(backup.kind, false), true);
  assert.equal(needsOwnerApproval(backup.kind, true), false);
  assert.equal(needsOwnerApproval("check", false), false);
});
