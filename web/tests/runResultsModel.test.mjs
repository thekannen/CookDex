import assert from "node:assert/strict";
import test from "node:test";

import {
  applyLabel,
  applyOptions,
  buildPlan,
  collectItems,
  defaultSelection,
  describeResult,
  hasItems,
} from "../src/features/run-results/model.mjs";

const previewResults = [
  { source: "cookdex.recipe_deduplicator", kind: "recipe_delete", items: [
    { slug: "guacamole-1", name: "Guacamole (1)", group: "duplicate", keep_name: "Guacamole", status: "planned" },
  ] },
  { source: "cookdex.recipe_junk_filter", kind: "recipe_delete", items: [
    { slug: "privacy-policy", name: "Privacy Policy", group: "junk", reason: "Utility page", status: "planned" },
    { slug: "gift-guide", name: "Gift Guide", group: "review", reason: "High-risk keyword", status: "planned" },
  ] },
  { source: "cookdex.recipe_name_normalizer", kind: "recipe_rename", items: [
    { slug: "banana-bread-2", old_name: "banana-bread-2", new_name: "Banana Bread", status: "planned" },
  ] },
  { source: "cookdex.data_maintenance", summary: { "Stages Run": 3 } },
];

test("preview selects junk, duplicates and renames, but not review candidates", () => {
  const collected = collectItems(previewResults);
  assert.equal(hasItems(collected), true);
  assert.deepEqual([...defaultSelection(collected)].sort(), [
    "delete:guacamole-1", "delete:privacy-policy", "rename:banana-bread-2",
  ]);
  assert.equal(
    describeResult(collected, { preview: true }),
    "Preview found 1 entry isn't a recipe, 1 to decide on, 1 duplicate and 1 name to clean up. Nothing in Mealie has changed yet."
  );
});

test("plan carries only selected items and edited names", () => {
  const collected = collectItems(previewResults);
  const selected = new Set(["delete:gift-guide", "delete:guacamole-1", "rename:banana-bread-2"]);
  const plan = buildPlan(collected, selected, { "banana-bread-2": "Grandma's Banana Bread " });
  assert.deepEqual(plan, {
    dedup: { delete: ["guacamole-1"], keep_names: {} },
    junk: { delete: ["gift-guide"] },
    names: { rename: { "banana-bread-2": { from: "banana-bread-2", to: "Grandma's Banana Bread" } } },
  });
  assert.equal(applyLabel(plan), "Remove 2 recipes and rename 1 recipe");
  assert.equal(applyLabel(buildPlan(collected, new Set())), "Nothing selected");
});

test("apply options turn the preview live with a backup", () => {
  const options = applyOptions({ dry_run: true, run_dedup: true, backup_first: undefined }, { junk: { delete: [] } });
  assert.equal(options.dry_run, false);
  assert.equal(options.backup_first, true);
  assert.equal(options.run_dedup, true);
});

test("applied result sentence counts applied and failed items", () => {
  const collected = collectItems([
    { kind: "recipe_delete", items: [
      { slug: "a", group: "junk", status: "applied" },
      { slug: "b", group: "duplicate", status: "error" },
      { slug: "c", group: "review", status: "skipped" },
    ] },
    { kind: "recipe_rename", items: [{ slug: "d", old_name: "d", new_name: "D", status: "applied" }] },
  ]);
  assert.equal(
    describeResult(collected, { preview: false }),
    "Applied: removed 1 recipe and renamed 1 recipe. 1 change failed; see details."
  );
});

test("a recipe removed in the batch is not also renamed", () => {
  const collected = collectItems([
    { kind: "recipe_delete", items: [{ slug: "chili-1", name: "chili-1", group: "duplicate", status: "planned" }] },
    { kind: "recipe_rename", items: [{ slug: "chili-1", old_name: "chili-1", new_name: "Chili", status: "planned" }] },
  ]);
  const plan = buildPlan(collected, defaultSelection(collected));
  assert.deepEqual(plan.names.rename, {});
  assert.equal(applyLabel(plan), "Remove 1 recipe");
});

test("filtering keeps only the requested groups", async () => {
  const { filterCollected } = await import("../src/features/run-results/model.mjs");
  const collected = collectItems(previewResults);
  const onlyJunk = filterCollected(collected, ["junk"]);
  assert.equal(onlyJunk.deleteGroups.junk.length, 1);
  assert.equal(onlyJunk.deleteGroups.duplicate.length, 0);
  assert.equal(onlyJunk.renames.length, 0);
  const plan = buildPlan(onlyJunk, defaultSelection(onlyJunk));
  assert.deepEqual(plan.junk.delete, ["privacy-policy"]);
  assert.deepEqual(plan.dedup.delete, []);
  assert.equal(filterCollected(collected, ["rename"]).renames.length, 1);
});

test("renames that repeat another recipe's name start unticked", () => {
  const collected = {
    deleteGroups: { junk: [], duplicate: [], review: [] },
    renames: [
      { slug: "a", old_name: "plum jam recipe", new_name: "Plum Jam Recipe", status: "planned" },
      { slug: "b", old_name: "Plum Jam (No Peel!)", new_name: "Plum Jam", status: "planned", conflict: "existing", conflict_with: "Plum Jam" },
    ],
  };
  const selected = defaultSelection(collected);
  assert.ok(selected.has("rename:a"));
  assert.ok(!selected.has("rename:b"));
});

test("an automation's cleanup step can be reviewed and applied on its own", async () => {
  const { reviewTarget, runWasPreview } = await import("../src/features/run-results/model.mjs");
  const run = {
    task_id: "workflow",
    options: { workflow: { mode: "preview", steps: [
      { task_id: "health-check", options: {} },
      { task_id: "clean-recipes", options: { dry_run: true, backup_first: false, run_names: false } },
    ] } },
  };
  assert.equal(runWasPreview(run), true);
  assert.deepEqual(reviewTarget(run), { task_id: "clean-recipes", options: { dry_run: true, run_names: false } });
  assert.equal(reviewTarget({ task_id: "workflow", options: { workflow: { steps: [{ task_id: "health-check" }] } } }), null);
  assert.deepEqual(reviewTarget({ task_id: "clean-recipes", options: { dry_run: true } }), { task_id: "clean-recipes", options: { dry_run: true } });
});

test("the review sheet can apply without a backup", () => {
  const plan = { junk: { delete: [] } };
  assert.equal(applyOptions({ dry_run: true }, plan).backup_first, true);
  assert.equal(applyOptions({ dry_run: true }, plan, { backupFirst: false }).backup_first, false);
  assert.equal(applyOptions({ dry_run: true, backup_first: false }, plan).backup_first, false);
});

test("a names finding and a name-clash finding each open only their own renames", async () => {
  const { filterCollected } = await import("../src/features/run-results/model.mjs");
  const collected = {
    deleteGroups: { junk: [], duplicate: [], review: [] },
    renames: [
      { slug: "soup-recipe", old_name: "Soup Recipe", new_name: "Soup", status: "planned" },
      { slug: "jam-recipe", old_name: "Jam Recipe", new_name: "Jam", status: "planned", conflict: "existing", conflict_with: "Jam" },
    ],
  };
  assert.deepEqual(filterCollected(collected, ["rename"]).renames.map((r) => r.slug), ["soup-recipe"]);
  assert.deepEqual(filterCollected(collected, ["name_clash"]).renames.map((r) => r.slug), ["jam-recipe"]);
  assert.equal(filterCollected(collected, []).renames.length, 2);  // a run opened from Tools shows everything
});

const categorizeResults = [
  { source: "cookdex.recipe_categorizer", kind: "recipe_categorize", items: [
    { slug: "soup", name: "Soup", status: "planned", categories: ["Dinner"], tags: ["Quick", "Warm"], tools: [] },
    { slug: "stew", name: "Stew", status: "planned", categories: ["Dinner"], tags: [], tools: ["Dutch Oven"] },
  ] },
  { source: "cookdex.recipe_categorizer", summary: { Planned: 2 } },
];

test("a Tag & Categorize preview is reviewed and applied from its saved run", async () => {
  const { describeCategorize, planForTask, reviewTarget, scopeToTask } = await import("../src/features/run-results/model.mjs");
  const run = { run_id: "run-1", task_id: "tag-categorize", status: "succeeded", options: { dry_run: true, method: "both", fill: "categories" } };
  assert.deepEqual(reviewTarget(run), { task_id: "tag-categorize", options: run.options });

  const collected = scopeToTask(collectItems(categorizeResults), "tag-categorize");
  assert.equal(hasItems(collected), true);
  assert.equal(describeResult(collected, { preview: true }), "Preview found 2 recipes to tag or categorize. Nothing in Mealie has changed yet.");
  assert.equal(describeCategorize(collected.categorize[0]), "Adds Category: Dinner · Tags: Quick, Warm");
  assert.equal(describeCategorize({ ...collected.categorize[1], replace: true }), "Sets Category: Dinner · Tool: Dutch Oven");

  const selected = defaultSelection(collected);
  selected.delete("categorize:stew");
  const plan = buildPlan(collected, selected, {}, { runId: run.run_id });
  assert.equal(applyLabel(plan), "Update 1 recipe");

  const options = applyOptions(run.options, plan, { taskId: "tag-categorize" });
  assert.deepEqual(options, {
    dry_run: false,
    method: "both",
    fill: "categories",
    backup_first: true,
    plan: { categorize: { from_run: "run-1", exclude: ["stew"] } },
  });
});

test("clean-recipes plans never carry a categorize section", async () => {
  const { planForTask } = await import("../src/features/run-results/model.mjs");
  const collected = collectItems([...previewResults, ...categorizeResults]);
  const plan = buildPlan(collected, defaultSelection(collected), {}, { runId: "run-2" });
  assert.equal(planForTask(plan, "clean-recipes").categorize, undefined);
  assert.deepEqual(Object.keys(planForTask(plan, "tag-categorize")), ["categorize"]);
});

test("an applied Tag & Categorize run says how many recipes changed", () => {
  const collected = collectItems([{ kind: "recipe_categorize", items: [
    { slug: "soup", status: "applied", categories: ["Dinner"] },
    { slug: "stew", status: "skipped", error: "It was filled in after the preview." },
    { slug: "pie", status: "error", error: "Mealie answered 500." },
  ] }]);
  assert.equal(describeResult(collected, { preview: false }), "Applied: tagged or categorized 1 recipe. 1 change failed; see details.");
});

test("the categorizer's summary gets its readable story, with preview skips called out", async () => {
  const { runStory } = await import("../src/features/activity/story.mjs");
  const run = { task_id: "tag-categorize", status: "succeeded", options: { dry_run: false } };
  const story = runStory(run, [{ source: "cookdex.recipe_categorizer", summary: {
    "Recipes Processed": "10/10", "Categories Added": 9, "Tags Added": 0, "Tools Added": 0, "Skipped Since Preview": 1,
  } }]);
  const section = story.sections[0];
  assert.equal(section.title, "AI suggestions");
  assert.ok(section.stats.some((item) => item.label === "Changed since the preview" && item.value === "1"));
});

test("applied categorize items read in the past tense, with skips first", async () => {
  const { describeCategorize, sortCategorize } = await import("../src/features/run-results/model.mjs");
  assert.equal(describeCategorize({ status: "applied", categories: ["Dinner"] }), "Added Category: Dinner");
  const order = sortCategorize([{ slug: "a", status: "applied" }, { slug: "b", status: "skipped" }, { slug: "c", status: "error" }]);
  assert.deepEqual(order.map((item) => item.slug), ["c", "b", "a"]);
});

test("withoutKept hides recipes left as is until they change", async () => {
  const { withoutKept } = await import("../src/features/run-results/model.mjs");
  const collected = {
    deleteGroups: {
      junk: [{ slug: "about-us", updated_at: "t1" }, { slug: "contact", updated_at: "t1" }],
      duplicate: [{ slug: "chili-2", updated_at: "t1" }, { slug: "soup-2", updated_at: "t1" }],
      review: [],
    },
    renames: [{ slug: "plum-jam", updated_at: "t1" }, { slug: "constructor", updated_at: "t1" }],
    categorize: [],
  };
  const kept = { "about-us": "t1", contact: "t0", "chili-2": "t2", "plum-jam": "" }; // t2: tagged by CookDex since the scan
  const out = withoutKept(collected, kept);
  assert.deepEqual(out.deleteGroups.junk.map((item) => item.slug), ["contact"]); // changed since: shown again
  assert.deepEqual(out.deleteGroups.duplicate.map((item) => item.slug), ["soup-2"]);
  assert.deepEqual(out.renames.map((item) => item.slug), ["constructor"]); // not mistaken for a built-in key
  assert.equal(withoutKept(collected, {}), collected);
});

import { renameSelectAllKeys, reviewTarget, reviewTargets, runWasPreview } from "../src/features/run-results/model.mjs";

test("Select all on renames leaves out name clashes and recipes removed in the batch", () => {
  const renames = [
    { slug: "a", status: "planned" },
    { slug: "b", status: "planned", conflict: "existing" },
    { slug: "c", status: "planned" },
    { slug: "d", status: "applied" },
  ];
  assert.deepEqual(renameSelectAllKeys(renames, new Set(["delete:c"])), ["rename:a"]);
});

test("A clash ticked by hand stays in Select all, so Select none can untick it", () => {
  const renames = [
    { slug: "a", status: "planned" },
    { slug: "b", status: "planned", conflict: "batch" },
  ];
  assert.deepEqual(renameSelectAllKeys(renames, new Set(["rename:b"])), ["rename:a", "rename:b"]);
});

test("An automation with clean and tag steps has a review for each", () => {
  const run = {
    task_id: "workflow",
    options: {
      workflow: {
        mode: "preview",
        steps: [
          { task_id: "clean-recipes", options: { backup_first: true, junk: true } },
          { task_id: "health-check", options: {} },
          { task_id: "tag-categorize", options: { method: "ai" } },
        ],
      },
    },
  };
  assert.deepEqual(reviewTargets(run), [
    { task_id: "clean-recipes", options: { junk: true, dry_run: true } },
    { task_id: "tag-categorize", options: { method: "ai", dry_run: true } },
  ]);
  assert.equal(reviewTarget(run).task_id, "clean-recipes");
  assert.deepEqual(reviewTargets({ task_id: "health-check", options: {} }), []);
  assert.equal(reviewTarget(null), null);
});

test("An applied automation run never reads as a preview", () => {
  // Automation runs carry no top-level dry_run, which once read as "preview".
  const applied = { task_id: "workflow", options: { workflow: { mode: "apply", steps: [] } } };
  assert.equal(runWasPreview(applied), false);
  assert.equal(runWasPreview({ task_id: "workflow", options: { workflow: { mode: "preview" } } }), true);
  assert.equal(runWasPreview({ task_id: "clean-recipes", options: { dry_run: false } }), false);
  assert.equal(runWasPreview({ task_id: "clean-recipes", options: { dry_run: true } }), true);
  const collected = collectItems([
    { kind: "recipe_delete", items: [{ slug: "x", name: "X", group: "junk", status: "applied" }] },
  ]);
  assert.equal(describeResult(collected, { preview: runWasPreview(applied) }), "Applied: removed 1 recipe.");
});

test("a re-categorize preview says what it takes off, beside what it adds", async () => {
  const { describeRemoved } = await import("../src/features/run-results/model.mjs");
  const item = { status: "planned", replace: true, tags: ["Quick"], removed: { categories: [], tags: ["Old", "Stale"], tools: ["Wok"] } };
  assert.equal(describeRemoved(item), "Removes Tags: Old, Stale · Tool: Wok");
  assert.equal(describeRemoved({ ...item, status: "applied" }), "Removed Tags: Old, Stale · Tool: Wok");
  assert.equal(describeRemoved({ status: "planned", tags: ["Quick"] }), "");
  assert.equal(describeRemoved({ status: "planned", removed: { categories: [], tags: [], tools: [] } }), "");
});
