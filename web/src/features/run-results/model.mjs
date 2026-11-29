// Turns a run's structured results (GET /runs/{id}/result) into what the
// review UI shows, and turns a person's selections back into an apply plan.
// Pure functions, so they can be tested without a browser.

import { plural } from "../../plural.mjs";

export const REVIEWABLE_TASKS = new Set(["clean-recipes", "tag-categorize"]);

/**
 * The jobs a reviewed preview can be applied with: the run's own job, or, for
 * an automation, each of its reviewable steps (Clean Recipes and Tag &
 * Categorize are reviewed and applied one at a time). Returns
 * [{ task_id, options }].
 */
export function reviewTargets(run) {
  if (!run) return [];
  if (REVIEWABLE_TASKS.has(run.task_id)) return [{ task_id: run.task_id, options: run.options || {} }];
  const steps = run.options?.workflow?.steps || [];
  const targets = [];
  for (const step of steps) {
    if (!REVIEWABLE_TASKS.has(step.task_id) || targets.some((target) => target.task_id === step.task_id)) continue;
    const { backup_first: _ignored, ...options } = step.options || {};
    targets.push({ task_id: step.task_id, options: { ...options, dry_run: true } });
  }
  return targets;
}

/** The first job a reviewed preview can be applied with, or null. */
export function reviewTarget(run) {
  return reviewTargets(run)[0] || null;
}

/** Whether a run only previewed changes. */
export function runWasPreview(run) {
  const workflow = run?.options?.workflow;
  if (workflow) return workflow.mode !== "apply";
  return run?.options?.dry_run !== false && !run?.options?.apply_cleanups;
}

const DELETE_GROUP_ORDER = ["junk", "review", "duplicate"];

export const DELETE_GROUP_COPY = {
  junk: {
    title: "Not recipes",
    hint: "Nothing here reads like a recipe. Selected by default; each one is kept in Recently deleted after it goes.",
  },
  review: {
    title: "Your call",
    hint: "These look off, but might be recipes. Nothing is removed unless you select it.",
  },
  duplicate: {
    title: "Duplicate recipes",
    hint: "Same source as another recipe. The most complete copy is kept; removed ones stay in Recently deleted for a while.",
  },
};

// Group the recorded items. Later entries for the same slug win, so a
// pipeline that re-reports an item shows its final state.
export function collectItems(results) {
  const deletes = new Map();
  const renames = new Map();
  const categorize = new Map();
  for (const entry of Array.isArray(results) ? results : []) {
    if (!Array.isArray(entry?.items)) continue;
    for (const item of entry.items) {
      if (!item || !item.slug) continue;
      if (entry.kind === "recipe_delete") deletes.set(item.slug, item);
      if (entry.kind === "recipe_rename") renames.set(item.slug, item);
      if (entry.kind === "recipe_categorize") categorize.set(item.slug, item);
    }
  }
  const groups = {};
  for (const group of DELETE_GROUP_ORDER) groups[group] = [];
  for (const item of deletes.values()) {
    const group = DELETE_GROUP_ORDER.includes(item.group) ? item.group : "junk";
    groups[group].push(item);
  }
  return { deleteGroups: groups, renames: [...renames.values()], categorize: [...categorize.values()] };
}

// Only the items the job being applied can act on: an automation that ran
// both Clean Recipes and Tag & Categorize is applied one job at a time.
export function scopeToTask(collected, taskId) {
  if (taskId === "tag-categorize") {
    const deleteGroups = Object.fromEntries(DELETE_GROUP_ORDER.map((group) => [group, []]));
    return { deleteGroups, renames: [], categorize: collected.categorize };
  }
  return { ...collected, categorize: [] };
}

// Narrow a collection to some groups, e.g. ["junk"] or ["rename"], so a
// Library finding opens only its own items. "rename" is the cleaned-up names
// that can go through; "name_clash" the ones another recipe already has.
// Leaves out recipes someone chose to leave as they are (`kept`: slug to when
// the recipe last changed), unless they've changed in Mealie since.
export function withoutKept(collected, kept) {
  if (!kept || !Object.keys(kept).length) return collected;
  const covered = (item) => {
    if (!Object.prototype.hasOwnProperty.call(kept, item.slug)) return false;
    const marked = kept[item.slug];
    return !marked || !item.updated_at || marked === item.updated_at;
  };
  const deleteGroups = {};
  for (const [group, items] of Object.entries(collected.deleteGroups)) deleteGroups[group] = items.filter((item) => !covered(item));
  return { ...collected, deleteGroups, renames: collected.renames.filter((item) => !covered(item)) };
}

export function filterCollected(collected, groups) {
  if (!Array.isArray(groups) || groups.length === 0) return collected;
  const keep = new Set(groups);
  const deleteGroups = {};
  for (const group of DELETE_GROUP_ORDER) {
    deleteGroups[group] = keep.has(group) ? collected.deleteGroups[group] : [];
  }
  const renames = collected.renames.filter((item) => keep.has(item.conflict ? "name_clash" : "rename"));
  const categorize = keep.has("categorize") ? collected.categorize : [];
  return { deleteGroups, renames, categorize };
}

export function hasItems(collected) {
  const { deleteGroups, renames, categorize = [] } = collected;
  return renames.length > 0 || categorize.length > 0 || DELETE_GROUP_ORDER.some((group) => deleteGroups[group].length > 0);
}

// What "Select all" on the renames ticks: planned renames, minus recipes
// removed in this batch, and minus name clashes, which need a decision (one
// already ticked by hand stays in, so "Select none" can untick it).
export function renameSelectAllKeys(renames, selected) {
  return renames
    .filter((item) => item.status === "planned" && !selected.has(`delete:${item.slug}`))
    .filter((item) => !item.conflict || selected.has(`rename:${item.slug}`))
    .map((item) => `rename:${item.slug}`);
}

// Items a preview selects before the person changes anything. Review
// candidates start unselected: they need a human decision.
export function defaultSelection(collected) {
  const selected = new Set();
  for (const group of ["junk", "duplicate"]) {
    for (const item of collected.deleteGroups[group]) {
      if (item.status === "planned") selected.add(`delete:${item.slug}`);
    }
  }
  for (const item of collected.renames) {
    // A new name another recipe already has (or will get) needs a decision.
    if (item.status === "planned" && !item.conflict) selected.add(`rename:${item.slug}`);
  }
  for (const item of collected.categorize || []) {
    if (item.status === "planned") selected.add(`categorize:${item.slug}`);
  }
  return selected;
}

// What one categorize item adds, e.g. "Adds Category: Dinner · Tags: Quick, Weeknight".
// Applied items say what was added; planned ones what would be.
// "Category: Dinner · Tags: Quick, Weeknight" from { categories, tags, tools }.
function taxonomyParts(lists) {
  const parts = [];
  for (const [field, one, many] of [["categories", "Category", "Categories"], ["tags", "Tag", "Tags"], ["tools", "Tool", "Tools"]]) {
    const names = (Array.isArray(lists?.[field]) ? lists[field] : []).filter(Boolean);
    if (names.length) parts.push(`${names.length === 1 ? one : many}: ${names.join(", ")}`);
  }
  return parts.join(" · ");
}

export function describeCategorize(item) {
  const parts = taxonomyParts(item);
  if (!parts) return "";
  const done = item.status === "applied";
  const verb = item.replace ? (done ? "Set" : "Sets") : done ? "Added" : "Adds";
  return `${verb} ${parts}`;
}

// What "Re-categorize All" takes off a recipe, e.g. "Removes Tags: Old, Stale".
// The categorizer lists it in `removed` as { categories, tags, tools }.
export function describeRemoved(item) {
  const parts = taxonomyParts(item?.removed);
  if (!parts) return "";
  return `${item.status === "applied" ? "Removed" : "Removes"} ${parts}`;
}

// Applied runs list what needs a look first: failures, then skips, then the rest.
const CATEGORIZE_ORDER = { error: 0, skipped: 1 };
export function sortCategorize(items) {
  return [...items].sort((a, b) => (CATEGORIZE_ORDER[a.status] ?? 2) - (CATEGORIZE_ORDER[b.status] ?? 2));
}

// One plain sentence for the top of the result.
export function describeResult(collected, { preview }) {
  const { deleteGroups, renames } = collected;
  const categorize = collected.categorize || [];
  const count = (items, status) => items.filter((item) => !status || item.status === status).length;
  const parts = [];
  if (preview) {
    const junk = count(deleteGroups.junk);
    const review = count(deleteGroups.review);
    const dupes = count(deleteGroups.duplicate);
    if (junk) parts.push(plural(junk, "entry isn't a recipe", "entries aren't recipes"));
    if (review) parts.push(`${review} to decide on`);
    if (dupes) parts.push(plural(dupes, "duplicate", "duplicates"));
    if (renames.length) parts.push(plural(renames.length, "name to clean up", "names to clean up"));
    const tagged = count(categorize, "planned");
    if (tagged) parts.push(plural(tagged, "recipe to tag or categorize", "recipes to tag or categorize"));
    if (!parts.length) return "Preview found nothing to change.";
    return `Preview found ${joinParts(parts)}. Nothing in Mealie has changed yet.`;
  }
  const removed = DELETE_GROUP_ORDER.reduce((total, group) => total + count(deleteGroups[group], "applied"), 0);
  const renamed = count(renames, "applied");
  const updated = count(categorize, "applied");
  const failed =
    DELETE_GROUP_ORDER.reduce((total, group) => total + count(deleteGroups[group], "error"), 0) +
    count(renames, "error") +
    count(categorize, "error");
  if (removed) parts.push(`removed ${plural(removed, "recipe", "recipes")}`);
  if (renamed) parts.push(`renamed ${plural(renamed, "recipe", "recipes")}`);
  if (updated) parts.push(`tagged or categorized ${plural(updated, "recipe", "recipes")}`);
  let sentence = parts.length ? `Applied: ${joinParts(parts)}.` : "No changes were applied.";
  if (failed) sentence += ` ${plural(failed, "change", "changes")} failed; see details.`;
  return sentence;
}

function joinParts(parts) {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

// Build the plan the task applies. Only selected items are included, and a
// rename carries the name the person approved (possibly edited). Tag &
// Categorize saves its planned changes with the preview run, so its plan names
// that run and the recipes left out.
export function buildPlan(collected, selected, editedNames = {}, { runId } = {}) {
  const plan = { dedup: { delete: [], keep_names: {} }, junk: { delete: [] }, names: { rename: {} } };
  const planned = (collected.categorize || []).filter((item) => item.status === "planned");
  if (planned.length && runId) {
    const chosen = planned.filter((item) => selected.has(`categorize:${item.slug}`));
    plan.categorize = {
      from_run: runId,
      exclude: planned.filter((item) => !selected.has(`categorize:${item.slug}`)).map((item) => item.slug),
      count: chosen.length,
    };
  }
  for (const group of DELETE_GROUP_ORDER) {
    for (const item of collected.deleteGroups[group]) {
      if (!selected.has(`delete:${item.slug}`)) continue;
      const section = group === "duplicate" ? "dedup" : "junk";
      plan[section].delete.push(item.slug);
      // The copy that stays takes the group's cleanest name.
      if (section === "dedup" && item.keep_slug && item.keep_new_name) plan.dedup.keep_names[item.keep_slug] = item.keep_new_name;
    }
  }
  for (const item of collected.renames) {
    if (!selected.has(`rename:${item.slug}`)) continue;
    // A recipe removed in the same batch can't also be renamed.
    if (selected.has(`delete:${item.slug}`)) continue;
    const to = String(editedNames[item.slug] ?? item.new_name ?? "").trim();
    if (!to || to === item.old_name) continue;
    plan.names.rename[item.slug] = { from: item.old_name, to };
  }
  return plan;
}

export function planSize(plan) {
  return {
    deletes: plan.dedup.delete.length + plan.junk.delete.length,
    renames: Object.keys(plan.names.rename).length,
    categorize: plan.categorize?.count || 0,
  };
}

export function applyLabel(plan) {
  const { deletes, renames, categorize } = planSize(plan);
  const parts = [];
  if (deletes) parts.push(`remove ${plural(deletes, "recipe", "recipes")}`);
  if (renames) parts.push(`rename ${plural(renames, "recipe", "recipes")}`);
  if (categorize) parts.push(`update ${plural(categorize, "recipe", "recipes")}`);
  if (!parts.length) return "Nothing selected";
  const text = joinParts(parts);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// Options for the live run that applies a reviewed preview. The operations
// match what the preview ran, so every approved item is in scope.
export function applyOptions(previewOptions, plan, { backupFirst, taskId } = {}) {
  const base = { ...(previewOptions || {}) };
  delete base.plan;
  const backup = backupFirst ?? base.backup_first !== false;
  return { ...base, dry_run: false, backup_first: backup, plan: planForTask(plan, taskId) };
}

// The part of a plan the job takes: Tag & Categorize only its own section.
export function planForTask(plan, taskId) {
  if (taskId === "tag-categorize") {
    const { count: _count, ...categorize } = plan.categorize || {};
    return { categorize };
  }
  const { categorize: _ignored, ...rest } = plan;
  return rest;
}
