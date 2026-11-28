"""Recipe Source URL Deduplicator.

Finds recipes in Mealie that share the same canonical source URL and keeps
only the best one, deleting the duplicates.

Canonical URL normalization:
  - Only http(s) URLs with a host; free-text sources are never grouped
  - Lowercase scheme and host, strip "www."
  - Normalize path (collapse // slashes, strip trailing /)
  - Remove common tracking query parameters (utm_*, fbclid, gclid, ref, etc.)
  - Sort remaining query parameters alphabetically
  - Keep the #fragment and ?s= (they can name one recipe on a shared page)

"Best" recipe selection (when multiple share a URL):
  - Prefer the one whose name does NOT end with a duplicate suffix like "(2)" or "(copy)"
  - Among ties, prefer the longest (most-complete) name
  - Among ties, prefer the longest slug (usually more descriptive)

Write mode: DELETE calls via Mealie HTTP API (or the database, with --use-db,
for recipes the API can't delete). Before each delete a copy of the duplicate
is kept in Recently deleted (see cookdex.deleted_recipes); without a copy, the
duplicate stays. Use DRY_RUN=true (the default) to preview without deleting.
"""
from __future__ import annotations

import argparse
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import kept_recipes
from .api_client import MealieApiClient, RecipeDeleteRefused, RecipeDeleteUncertain
from .config import env_or_config, resolve_mealie_api_key, resolve_mealie_url, resolve_repo_path, to_bool
from .db_client import resolve_db_client, wants_db
from .deleted_recipes import CopyError, RecipeArchive
from .recipe_dredger.url_utils import canonicalize_url
from .reporting import emit_items, emit_summary, load_apply_plan
from .recipe_times import has_time

DEFAULT_REPORT = "reports/recipe_dedup_report.json"

_DUPLICATE_SUFFIX_RE = re.compile(r"\s*\((?:\d+|copy(?:\s+\d+)?)\)$", re.IGNORECASE)

_SOURCE_FIELDS = ("orgURL", "originalURL", "source")


def _extract_source(recipe: dict[str, Any]) -> str:
    for field in _SOURCE_FIELDS:
        val = recipe.get(field)
        if val and str(val).strip():
            return str(val).strip()
    return ""


def _has_duplicate_suffix(name: str) -> bool:
    return bool(_DUPLICATE_SUFFIX_RE.search(name))


def _completeness(recipe: dict[str, Any]) -> int:
    """How much a copy has, from what the recipe list shows."""
    checks = (
        len(str(recipe.get("description") or "").strip()) > 20,
        bool(recipe.get("image")),
        has_time(recipe),
        bool(recipe.get("recipeServings") or recipe.get("recipeYield") or recipe.get("recipeYieldQuantity")),
        bool(recipe.get("tags")),
        bool(recipe.get("recipeCategory")),
        bool(recipe.get("tools")),
        bool(recipe.get("rating")),
        # Mealie 3.29 dropped lastMade from recipes; it's then missing for every
        # copy alike, so it can't tip which one is kept.
        bool(recipe.get("lastMade")),
    )
    return sum(checks)


def _recipe_score(recipe: dict[str, Any]) -> tuple[int, int, int]:
    """Higher is better. Used to pick the keeper from a duplicate group.

    The most complete copy wins; among equals, one without a copy suffix, then
    the shorter slug (the original, not "-1"). The name is chosen separately
    (see best_name), so a messy title never decides which copy stays.
    """
    name = str(recipe.get("name") or "")
    slug = str(recipe.get("slug") or "")
    return (_completeness(recipe), 0 if _has_duplicate_suffix(name) else 1, -len(slug))


def _is_clean_name(name: str) -> bool:
    """A name worth giving the kept copy: no copy suffix, not all lowercase."""
    name = name.strip()
    return bool(name) and not _has_duplicate_suffix(name) and any(c.isupper() for c in name)


def best_name(group: list[dict[str, Any]], keeper: dict[str, Any]) -> str:
    """The name the kept copy should have: one the group already uses.

    The keeper's own title is never rewritten by the name cleanup (that
    turned "Slow-Cooker Chili" into "Slow Cooker Chili"). It only takes
    another copy's clean name, the shortest that its own name contains (SEO
    extras only ever add words), or any clean name when its own is all
    lowercase. Failing that, a copy suffix like "(1)" is dropped.
    """
    own = str(keeper.get("name") or "").strip()
    base = _DUPLICATE_SUFFIX_RE.sub("", own).strip() or own
    lowercase = not any(c.isupper() for c in own)
    clean = sorted({str(r.get("name") or "").strip() for r in group if _is_clean_name(str(r.get("name") or ""))}, key=len)
    candidates = clean if lowercase else [n for n in clean if n.casefold() in base.casefold()]
    return candidates[0] if candidates else base


@dataclass
class DedupGroup:
    canonical_url: str
    keeper: dict[str, Any]
    duplicates: list[dict[str, Any]]
    keep_name: str = ""  # the name the keeper should end up with

    @property
    def rename_to(self) -> str:
        """The keeper's better name, or "" when its own is already best."""
        current = str(self.keeper.get("name") or "").strip()
        return self.keep_name if self.keep_name and self.keep_name != current else ""


def _same_recipe(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two list rows are one recipe (the list can repeat a row)."""
    return any(a.get(key) and a.get(key) == b.get(key) for key in ("id", "slug"))


def _group_duplicates(recipes: list[dict[str, Any]]) -> list[DedupGroup]:
    by_url: dict[str, list[dict[str, Any]]] = {}
    for recipe in recipes:
        src = _extract_source(recipe)
        if not src:
            continue
        # Only real web addresses: free text such as "Grandma" isn't a source.
        canon = canonicalize_url(src, for_dedup=True)
        if not canon:
            continue
        bucket = by_url.setdefault(canon, [])
        # A row repeated across list pages is the same recipe, not a copy.
        if not any(_same_recipe(recipe, other) for other in bucket):
            bucket.append(recipe)

    groups: list[DedupGroup] = []
    for canon_url, group in by_url.items():
        if len(group) < 2:
            continue
        sorted_group = sorted(group, key=_recipe_score, reverse=True)
        keeper = sorted_group[0]
        duplicates = [r for r in sorted_group[1:] if not _same_recipe(r, keeper)]
        if not duplicates:
            continue
        groups.append(DedupGroup(
            canonical_url=canon_url,
            keeper=keeper,
            duplicates=duplicates,
            keep_name=best_name(sorted_group, keeper),
        ))
    return groups


class RecipeDeduplicator:
    def __init__(
        self,
        client: MealieApiClient,
        *,
        dry_run: bool = True,
        apply: bool = False,
        use_db: bool = False,
        report_file: Path | str = DEFAULT_REPORT,
        archive: RecipeArchive | None = None,
    ) -> None:
        self.client = client
        # Where a copy of each removed duplicate goes, so it can be restored.
        self.archive = archive if archive is not None else RecipeArchive(client=client)
        self.dry_run = dry_run
        self.apply = apply
        self.use_db = use_db
        self.report_file = Path(report_file)
        self._db = None
        # Deletes run on worker threads, but a database connection holds one
        # transaction at a time: without this, one thread's rollback undoes
        # another's half-finished delete, or its commit keeps it half done.
        self._db_lock = threading.Lock()

    def run(self) -> dict[str, Any]:
        executable = self.apply and not self.dry_run

        print("[start] Fetching all recipes from API ...", flush=True)
        recipes = self.client.get_recipes()
        total = len(recipes)

        groups = _group_duplicates(recipes)
        # Recipes someone chose to leave as they are aren't removed, and a kept
        # copy isn't renamed.
        kept = kept_recipes.load()
        kept_keepers: set[str] = set()
        if kept:
            for group in groups:
                group.duplicates = [d for d in group.duplicates if not kept_recipes.is_kept(d, kept)]
                if kept_recipes.is_kept(group.keeper, kept):
                    group.keep_name = ""
                    kept_keepers.add(str(group.keeper.get("slug") or ""))
            groups = [g for g in groups if g.duplicates]
        total_dupes = sum(len(g.duplicates) for g in groups)
        print(
            f"[start] {total} recipes scanned -> {len(groups)} duplicate groups, "
            f"{total_dupes} recipes to remove",
            flush=True,
        )

        action_log: list[dict] = []
        deleted = 0
        failed = 0
        refused = 0
        action_idx = 0

        plan = load_apply_plan("dedup")
        approved = None if plan is None else {str(slug) for slug in plan.get("delete") or []}
        skipped_entries: list[dict[str, Any]] = []

        if executable:
            # Collect all delete work items, then execute in parallel. With a
            # reviewed plan, only approved duplicates that still qualify go.
            work_items: list[tuple[DedupGroup, dict[str, Any]]] = []
            for group in groups:
                for dupe in group.duplicates:
                    if approved is not None and str(dupe.get("slug") or "") not in approved:
                        skipped_entries.append({
                            "canonical_url": group.canonical_url,
                            "keeper_slug": str(group.keeper.get("slug") or ""),
                            "keeper_name": str(group.keeper.get("name") or ""),
                            "removed_slug": str(dupe.get("slug") or ""),
                            "removed_name": str(dupe.get("name") or ""),
                            "updated_at": kept_recipes.stamp(dupe),
                            "status": "skipped",
                        })
                        continue
                    work_items.append((group, dupe))
            to_delete = len(work_items)

            def _delete_one(item: tuple[DedupGroup, dict[str, Any]]) -> dict[str, Any]:
                grp, dupe = item
                keeper_slug = str(grp.keeper.get("slug") or "")
                keeper_name = str(grp.keeper.get("name") or "")
                dupe_slug = str(dupe.get("slug") or "")
                dupe_name = str(dupe.get("name") or "")
                entry: dict[str, Any] = {
                    "canonical_url": grp.canonical_url,
                    "keeper_slug": keeper_slug,
                    "keeper_name": keeper_name,
                    "removed_slug": dupe_slug,
                    "removed_name": dupe_name,
                    "updated_at": kept_recipes.stamp(dupe),
                }
                # Keep a copy first, whichever way it's deleted; without one, it stays.
                try:
                    copy = self.archive.save(
                        dupe_slug, reason=f"Duplicate of '{keeper_name}', which was kept", reason_code="duplicate",
                    )
                except CopyError as exc:
                    entry["status"] = "error"
                    entry["error"] = f"Not deleted: {exc}"
                    return entry
                uncertain = False
                try:
                    self.client.delete_recipe(dupe_slug)
                    entry["status"] = "deleted"
                except Exception as api_exc:
                    uncertain = isinstance(api_exc, RecipeDeleteUncertain)
                    if self._try_db_delete(dupe_slug):
                        entry["status"] = "deleted"
                        entry["method"] = "db"
                    elif isinstance(api_exc, RecipeDeleteRefused):
                        # One stubborn recipe shouldn't fail the run; it's left as it was.
                        entry["status"] = "skipped"
                        entry["error"] = str(api_exc)
                    else:
                        entry["status"] = "error"
                        entry["error"] = str(api_exc)
                # Kept when it's gone, or when Mealie couldn't say whether it is.
                if entry["status"] == "deleted" or uncertain:
                    entry["copy_id"] = copy["id"]
                else:
                    self.archive.forget(copy["id"])
                return entry

            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = {pool.submit(_delete_one, item): item for item in work_items}
                for future in as_completed(futures):
                    action_idx += 1
                    entry = future.result()
                    if entry["status"] == "deleted":
                        deleted += 1
                        method = f" (via {entry['method']})" if entry.get("method") else ""
                        print(f"[ok] {action_idx}/{to_delete} {entry['removed_slug']} kept={entry['keeper_slug']}{method}", flush=True)
                    elif entry["status"] == "skipped":
                        refused += 1
                        print(f"[skip] {entry['removed_slug']}: {entry['error']}", flush=True)
                    else:
                        failed += 1
                        print(f"[error] {entry['removed_slug']}: {entry.get('error', 'unknown')}", flush=True)
                    action_log.append(entry)
        else:
            for group in groups:
                keeper_slug = str(group.keeper.get("slug") or "")
                keeper_name = str(group.keeper.get("name") or "")
                for dupe in group.duplicates:
                    dupe_slug = str(dupe.get("slug") or "")
                    dupe_name = str(dupe.get("name") or "")
                    action_idx += 1
                    entry = {
                        "canonical_url": group.canonical_url,
                        "keeper_slug": keeper_slug,
                        "keeper_name": keeper_name,
                        "removed_slug": dupe_slug,
                        "removed_name": dupe_name,
                        "updated_at": kept_recipes.stamp(dupe),
                        "status": "planned",
                    }
                    better = f" (renamed '{group.rename_to}')" if group.rename_to else ""
                    print(f"[plan] {dupe_slug}: would delete '{dupe_name}', keeping '{keeper_name}'{better}", flush=True)
                    action_log.append(entry)

        # Give each kept copy the cleanest name in its group, once one of its
        # duplicates is gone (their slug may be the one the new name needs).
        keeper_renames: list[dict[str, Any]] = []
        if executable:
            keep_names = None if plan is None else {str(k): str(v) for k, v in (plan.get("keep_names") or {}).items()}
            removed = {entry["removed_slug"] for entry in action_log if entry.get("status") == "deleted"}
            for group in groups:
                keeper_slug = str(group.keeper.get("slug") or "")
                new_name = "" if keeper_slug in kept_keepers else (
                    group.rename_to if keep_names is None else keep_names.get(keeper_slug, "")
                )
                if not new_name or not any(str(d.get("slug") or "") in removed for d in group.duplicates):
                    continue
                entry = {"slug": keeper_slug, "old_name": str(group.keeper.get("name") or ""), "new_name": new_name}
                try:
                    self.client.patch_recipe(keeper_slug, {"name": new_name})
                    entry["status"] = "applied"
                    print(f"[ok] kept {keeper_slug} renamed to '{new_name}'", flush=True)
                except Exception as exc:  # noqa: BLE001 - reported per recipe
                    entry["status"] = "error"
                    entry["error"] = str(exc)
                    print(f"[warn] Couldn't rename the kept copy {keeper_slug}: {exc}", flush=True)
                keeper_renames.append(entry)
            if keeper_renames:
                emit_items("recipe_rename", keeper_renames)

        keep_new = {str(g.keeper.get("slug") or ""): g.rename_to for g in groups if g.rename_to}
        action_log.extend(skipped_entries)
        emit_items("recipe_delete", [
            {
                "slug": entry["removed_slug"],
                "name": entry["removed_name"],
                "group": "duplicate",
                "reason": (
                    f"Same source as '{entry['keeper_name']}', the more complete copy, which is kept"
                    + (f" and named '{keep_new[entry['keeper_slug']]}'" if keep_new.get(entry["keeper_slug"]) else "")
                ),
                "keep_slug": entry["keeper_slug"],
                "keep_name": entry["keeper_name"],
                **({"keep_new_name": keep_new[entry["keeper_slug"]]} if keep_new.get(entry["keeper_slug"]) else {}),
                "source_url": entry["canonical_url"],
                "status": {"deleted": "applied"}.get(entry["status"], entry["status"]),
                **({"updated_at": entry["updated_at"]} if entry.get("updated_at") else {}),
                **({"error": entry["error"]} if entry.get("error") else {}),
            }
            for entry in action_log
        ])

        report: dict[str, Any] = {
            "summary": {
                "total_recipes": total,
                "duplicate_groups": len(groups),
                "duplicates_found": total_dupes,
                "deleted": deleted,
                "failed": failed,
                "not_deleted": refused,
                "mode": "apply" if executable else "audit",
            },
            "actions": action_log,
        }

        self.report_file.parent.mkdir(parents=True, exist_ok=True)
        self.report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        mode = "apply" if executable else "audit"
        print(
            f"[done] {total_dupes} duplicate(s) across {len(groups)} group(s) — "
            f"{deleted} deleted ({mode} mode)",
            flush=True,
        )
        if self._db is not None:
            try:
                self._db.close()
            except Exception:
                pass

        emit_summary({
            "__title__": "Deduplicator",
            "Total Recipes": total,
            "Duplicate Groups": len(groups),
            "Duplicates Found": total_dupes,
            "Deleted": deleted,
            "Failed": failed,
            **({"Not Deleted": refused} if refused else {}),
            "Mode": mode,
        })
        return report


    def _try_db_delete(self, slug: str) -> bool:
        """Attempt to delete a recipe via direct DB access. Returns True on success."""
        if not self.use_db:
            return False
        with self._db_lock:
            try:
                if self._db is None:
                    self._db = resolve_db_client()
                if self._db is None:
                    return False
                return self._db.delete_recipe(slug)
            except Exception as exc:
                print(f"[warning] DB delete fallback failed for {slug}: {exc}", flush=True)
                return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Deduplicate recipes by canonical source URL.")
    parser.add_argument("--apply", action="store_true", help="Delete duplicate recipes from Mealie.")
    parser.add_argument("--use-db", action="store_true", help="Fall back to direct DB delete for corrupted recipes.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    dry_run = bool(env_or_config("DRY_RUN", "runtime.dry_run", False, to_bool))
    if dry_run:
        print("[start] runtime.dry_run=true (writes disabled; planning only).", flush=True)
    deduplicator = RecipeDeduplicator(
        MealieApiClient(
            base_url=resolve_mealie_url(),
            api_key=resolve_mealie_api_key(required=True),
            timeout_seconds=60,
            retries=3,
            backoff_seconds=0.4,
        ),
        dry_run=dry_run,
        apply=bool(args.apply),
        use_db=wants_db(args.use_db),
        report_file=resolve_repo_path(DEFAULT_REPORT),
    )
    report = deduplicator.run()
    return 1 if report["summary"]["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
