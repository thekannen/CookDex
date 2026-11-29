// Wording for staged Organize changes. Pure, so it can be tested in Node.

import { plural } from "../../plural.mjs";


export function describeChange(change, { short = false } = {}) {
  if (change.kind === "cookbooks") {
    const name = change.to?.name || change.name;
    if (change.op === "create") return short ? "New" : `Create cookbook “${name}”`;
    if (change.op === "update") {
      if (short) return name !== change.name ? `→ ${name}` : "Edited";
      return name !== change.name ? `Update cookbook “${change.name}” (renamed to “${name}”)` : `Update cookbook “${name}”`;
    }
    if (change.op === "delete") return short ? "Delete" : `Delete cookbook “${change.name}”`;
  }
  const noun = { tags: "tag", categories: "category", tools: "tool", labels: "label", foods: "food", units: "unit" }[change.kind];
  if (noun && (change.op === "create" || change.op === "update")) {
    const name = change.to?.name || change.name;
    if (change.op === "create") return short ? "New" : `Create ${noun} “${name}”`;
    if (name !== change.name) return short ? `→ ${name}` : `Rename ${noun} “${change.name}” to “${name}”`;
    if (noun === "label") return short ? "Recolored" : `Recolor label “${name}”`;
    return short ? "Edited" : `Edit ${noun} “${name}”`;
  }
  if (change.op === "rename") return short ? `→ ${change.to}` : `Rename “${change.name}” to “${change.to}”`;
  if (change.op === "merge") return short ? `Merge into “${change.target_name}”` : `Merge “${change.name}” into “${change.target_name}”`;
  if (change.op === "delete") return short ? "Delete" : `Delete “${change.name}”`;
  return String(change.op);
}

export function stagedSummary(changes) {
  const counts = { rename: 0, merge: 0, delete: 0, create: 0, update: 0 };
  for (const change of changes) counts[change.op] = (counts[change.op] || 0) + 1;
  const parts = [];
  if (counts.merge) parts.push(plural(counts.merge, "merge"));
  if (counts.rename) parts.push(plural(counts.rename, "rename"));
  if (counts.delete) parts.push(plural(counts.delete, "delete"));
  if (counts.create) parts.push(`${counts.create} new`);
  if (counts.update) parts.push(plural(counts.update, "edit"));
  return `${plural(changes.length, "change")} staged: ${parts.join(", ")}`;
}

/** The question asked before staged changes are thrown away. */
export function discardQuestion(changes, backend = "Mealie") {
  return {
    title: `Discard ${plural(changes.length, "staged change")}?`,
    message: `Nothing has been sent to ${backend} yet. Discarding drops them, and you'd have to stage them again.`,
    confirmLabel: "Discard",
    danger: true,
  };
}

// Group for the confirmation dialog, e.g. [["Tags: merges", [...]], ...].
export function groupChanges(changes) {
  const order = ["merge", "rename", "create", "update", "delete"];
  const titles = { merge: "merges", rename: "renames", create: "new", update: "edits", delete: "deletions" };
  const groups = new Map();
  for (const change of [...changes].sort((a, b) => order.indexOf(a.op) - order.indexOf(b.op))) {
    const kind = change.kind.charAt(0).toUpperCase() + change.kind.slice(1);
    const key = `${kind}: ${titles[change.op]}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(change);
  }
  return [...groups.entries()];
}


// A backup protects what a change could lose. Adding something new, or
// removing something nothing uses, loses nothing, and a backup of a large
// library takes minutes, so those changes skip it.
export function needsBackup(changes) {
  return changes.some((change) => !(change.op === "create" || (change.op === "delete" && change.unused)));
}

// Whether this apply backs up first: only when a change could lose something,
// and the person can still say no (they may have just made a backup).
export function applyBackupFirst(changes, wantBackup = true) {
  return needsBackup(changes) && wantBackup !== false;
}

// Whether nothing uses an entry. Mealie v3.29+ says so itself (`unused`), and
// also counts shopping lists, so a food or label on a list with no recipes
// isn't unused. Older Mealie: no recipes (or foods) use it.
export function isUnused(item) {
  return item.unused ?? item.count === 0;
}

// Used only by a shopping list: no recipes or foods, but Mealie keeps it.
export function onShoppingList(item) {
  return item.count === 0 && item.unused === false;
}

// Entries nothing uses, and whether to offer removing them all. When
// none of them are used yet, as on a fresh library or right after adding a
// starter set, nothing is offered for bulk removal.
export function unusedOffer(items) {
  const unused = (items || []).filter(isUnused);
  return { unused, canClearAll: unused.length > 0 && unused.length < (items || []).length };
}

export function dependencyProblem(changes) {
  const removed = new Set(changes.filter((c) => ["merge", "delete"].includes(c.op)).map((c) => `${c.kind}:${c.id}`));
  return changes.some((c) => c.op === "merge" && removed.has(`${c.kind}:${c.target_id}`))
    ? "A merge target is also being merged or deleted. Keep the target, or choose another one."
    : "";
}

// Job status includes backup and cookbook failures, which may not have an
// individual taxonomy_change record. Only discard changes confirmed applied.
export function applyOutcome(run, result) {
  const items = (result?.results || []).filter((e) => e.kind === "taxonomy_change").flatMap((e) => e.items || []);
  const applied = items.filter((i) => i.status === "applied");
  const remaining = items.filter((i) => i.status !== "applied");
  const count = applied.length;
  if (run?.status === "canceled" && !run?.started_at) {
    return { applied, tone: "warning", text: "Stopped before it started, so nothing changed. Your changes are still staged." };
  }
  if ((result?.status || run?.status) !== "succeeded") {
    return { applied, tone: "warning", text: `Applying changes ${run?.status === "canceled" ? "was canceled" : "failed"}. ${count} change${count === 1 ? " was" : "s were"} applied. Open Recent activity in Tools for details; unapplied changes are still staged.` };
  }
  if (remaining.length) {
    return { applied, tone: "warning", text: `Applied ${count} of ${items.length} changes. ${remaining.length} skipped: ${remaining[0].error || "see Recent activity in Tools"}. Unapplied changes are still staged.` };
  }
  if (!items.length) {
    return { applied, tone: "warning", text: "No changes were confirmed applied. Your changes are still staged. Check Recent activity in Tools before retrying." };
  }
  return { applied, tone: "success", text: `Applied ${count} change${count === 1 ? "" : "s"} to Mealie.` };
}

// "Delete all unused": only the rows on screen (search and filter applied),
// not already staged, and not named by a cookbook's filter (Mealie refuses
// those, and the row's own Delete is disabled for them).
export function bulkUnusedDeletes(rows, staged, kind) {
  return (rows || [])
    .filter((item) => isUnused(item) && !staged[item.id] && !item.cookbooks?.length)
    .map((item) => ({ op: "delete", kind, id: item.id, name: item.name, unused: true }));
}

// "Merge all suggested": only the rows on screen, not already staged, and
// never into something that is itself staged or merged in the same batch
// (the plan would refuse that chain).
export function bulkSuggestedMerges(rows, staged, kind) {
  const candidates = (rows || []).filter((item) => item.merge_into && !staged[item.id]);
  const sources = new Set(candidates.map((item) => item.id));
  return candidates
    .filter((item) => !staged[item.merge_into.id] && !sources.has(item.merge_into.id))
    .map((item) => ({ op: "merge", kind, id: item.id, name: item.name, target_id: item.merge_into.id, target_name: item.merge_into.name }));
}
