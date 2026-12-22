"""Merge near-duplicate tags and categories with Mealie's native merge routes.

Mealie v3.25 added ``POST /organizers/{tags,categories}/merge``, which repoints
every recipe from the source organizer to the target and deletes the source.
Tools have no such route, so they are not handled here.

Matching is deliberately conservative: two names are merged only when they
differ by case, whitespace, punctuation, accents, ``&`` vs ``and``, or a plural
ending on the last word whose singular form also exists as its own entry.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

from .api_client import MealieApiClient
from .atomic_write import atomic_write_text, file_lock
from .cookbook_filters import CookbookFilterParseError, normalize_query_filter_string, parse_cookbook_filter
from .config import (
    env_or_config,
    resolve_repo_path,
    to_bool,
)
from .reporting import emit_summary

# Organizer endpoint -> key holding that organizer's list on a recipe summary.
KINDS: dict[str, str] = {"tags": "tags", "categories": "recipeCategory"}
_SINGULAR = {"tags": "tag", "categories": "category"}
_NOUNS = {**_SINGULAR, "tools": "tool", "labels": "label", "foods": "food"}

# Merges whose cookbook filters may still need repointing, kept across runs so a
# job stopped between a merge and its repoint finishes the repoint next time.
PENDING_REPOINTS = "cookbook_repoints_pending.json"


def _ids(items: list[dict[str, Any]]) -> set[str]:
    return {str(item.get("id") or "") for item in items}


def default_pending_path() -> Path:
    base = env_or_config("CHECKPOINT_DIR", "cache/maintenance")
    return resolve_repo_path(str(base)) / PENDING_REPOINTS


_APOSTROPHES = re.compile(r"['‘’`]")
_NON_WORD = re.compile(r"[\W_]+")


@dataclass
class OrganizerMergeAction:
    kind: str
    source_id: str
    source_name: str
    target_id: str
    target_name: str
    group_id: str
    normalized_name: str
    source_usage: int
    target_usage: int


def normalize_name(name: str) -> str:
    """Fold case, accents, punctuation, and ``&`` so cosmetic variants share a key."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().replace("&", " and ")
    text = _APOSTROPHES.sub("", text)
    return " ".join(_NON_WORD.sub(" ", text).split())


def singular_candidates(key: str) -> list[str]:
    """Possible singular forms of a normalized key, changing only the last word."""
    head, _, last = key.rpartition(" ")
    if not last.isalpha() or not last.endswith("s") or last.endswith("ss"):
        return []
    stems = [last[:-1]]
    if last.endswith("es"):
        stems.append(last[:-2])
    if last.endswith("ies"):
        stems.append(last[:-3] + "y")
    prefix = f"{head} " if head else ""
    return [prefix + stem for stem in stems if len(stem) >= 3]


def build_duplicate_groups(
    items: list[dict[str, Any]], key_of: Callable[[str], str] = normalize_name
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Group organizers that are clearly the same thing.

    A plural key is folded into its singular only when the singular already
    exists as its own entry in the same Mealie group, so no new spellings are
    invented. The group is labelled with the shortest (singular) key.
    """
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        item_id = str(item.get("id") or "").strip()
        key = key_of(str(item.get("name") or ""))
        if not item_id or not key:
            continue
        group_id = str(item.get("groupId") or "").strip()
        by_key.setdefault((group_id, key), []).append(item)

    parent: dict[tuple[str, str], tuple[str, str]] = {k: k for k in by_key}

    def find(node: tuple[str, str]) -> tuple[str, str]:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for group_id, key in sorted(by_key):
        for candidate in singular_candidates(key):
            other = (group_id, candidate)
            if other in by_key:
                a, b = find((group_id, key)), find(other)
                if a != b:
                    # Root on the shorter key so the label is the singular form.
                    keep, drop = sorted((a, b), key=lambda k: (len(k[1]), k[1]))
                    parent[drop] = keep

    merged: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for node in sorted(by_key):
        merged.setdefault(find(node), []).extend(by_key[node])
    return {key: value for key, value in merged.items() if len(value) > 1}


_STRAY_SYMBOLS = re.compile(r"[^\w\s'&.,-]")


def choose_canonical(candidates: list[dict[str, Any]], usage: dict[str, int]) -> dict[str, Any]:
    """Pick the most-used entry; ties prefer tidy names, then a stable order."""

    def rank(item: dict[str, Any]) -> tuple[Any, ...]:
        name = str(item.get("name") or "")
        untidy = name != " ".join(name.split())
        # Parser leftovers like "Salt +", "eggs (*)" or "(Extra)" lose to a clean spelling.
        stray_symbols = bool(_STRAY_SYMBOLS.search(name))
        # The singular reads as the name of the thing: "anchovy" over "anchovies".
        length = len(normalize_name(name))
        # "Quick Meal" reads better than "QUICK MEAL" or "quick meal".
        single_case = name == name.upper() or name == name.lower()
        usage_rank = -usage.get(str(item.get("id") or ""), 0)
        return (usage_rank, untidy, stray_symbols, length, single_case, name.casefold(), name, str(item.get("id") or ""))

    return sorted(candidates, key=rank)[0]


def _repointed(query_filter: str, merged_ids: dict[str, str]) -> str:
    """*query_filter* with every quoted merged-away id replaced by the kept one."""
    for source_id, target_id in merged_ids.items():
        pattern = rf"([\"']){re.escape(source_id)}\1"
        query_filter = re.sub(pattern, rf"\g<1>{target_id}\g<1>", query_filter, flags=re.IGNORECASE)
    return query_filter


class CookbookRepointer:
    """Keeps cookbook filters pointing at what a merge kept.

    Mealie's merges leave cookbook filters naming the deleted source. Each
    merge is noted on disk first, then its cookbooks are repointed straight
    away; a run stopped in between finishes the repoint next time
    (``resume_pending``). Used by every job that merges something a filter
    can name: tags, categories, tools, labels and foods.
    """

    def __init__(self, client: Any, pending_file: Path | str | None = None) -> None:
        self.client = client
        self.pending_file = Path(pending_file) if pending_file else default_pending_path()
        self.stats = {"repointed": 0, "failed": 0, "unchecked": 0}
        self._pending: dict[str, dict[str, str]] | None = None
        self._cookbooks: list[dict[str, Any]] | None = None
        self._cookbooks_error: Exception | None = None

    @property
    def pending(self) -> dict[str, dict[str, str]]:
        """This run's notes: those on disk when it started, and its own."""
        if self._pending is None:
            self._pending = self._read_pending()
        return self._pending

    def _read_pending(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self.pending_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {
            str(source): {"kind": str(entry["kind"]), "target_id": str(entry["target_id"])}
            for source, entry in (data.items() if isinstance(data, dict) else [])
            if isinstance(entry, dict) and entry.get("kind") and entry.get("target_id")
        }

    def _note(self, source_id: str, entry: dict[str, str]) -> None:
        self.pending[source_id] = entry
        self._change_file(add={source_id: entry})

    def _drop_notes(self, source_ids: Iterable[str]) -> None:
        gone = [source_id for source_id in source_ids if self.pending.pop(source_id, None) is not None]
        if gone:
            self._change_file(drop=gone)

    def _change_file(self, *, add: dict[str, dict[str, str]] | None = None, drop: Iterable[str] = ()) -> None:
        """Change only this run's notes: another run may have added its own since."""
        with file_lock(self.pending_file):
            dropped = set(drop)
            notes = {key: note for key, note in {**self._read_pending(), **(add or {})}.items() if key not in dropped}
            if notes:
                atomic_write_text(self.pending_file, json.dumps(notes, indent=2, sort_keys=True))
            else:
                self.pending_file.unlink(missing_ok=True)

    def merge_and_repoint(
        self,
        kind: str,
        source_id: str,
        target_id: str,
        merge: Callable[[], Any],
        current_ids: Callable[[], set[str]],
    ) -> None:
        """Merge, then repoint cookbook filters straight away.

        A merge that raises is checked against ``current_ids()``: when the
        source is gone and the target still there, Mealie did merge, so the
        filters are repointed anyway. A real failure re-raises the merge's
        error; when the check itself fails, the note stays for the next run.
        """
        self._note(source_id, {"kind": kind, "target_id": target_id})
        try:
            merge()
        except Exception as exc:
            try:
                ids = current_ids()
            except Exception:
                raise exc  # can't tell; the note stays for the next run
            if source_id in ids or target_id not in ids:
                self._drop_notes([source_id])
                raise
            print(f"[info] The merge into '{target_id}' reported an error ({exc}), but Mealie did merge it.", flush=True)
        self._repoint({source_id: target_id})

    def resume_pending(self, current_ids: Callable[[str], set[str] | None]) -> None:
        """Finish repoints a stopped run left behind.

        ``current_ids(kind)`` lists the ids that exist now, or None for a kind
        the caller doesn't handle (that note waits for a job that does). A
        noted source that is gone was merged, so its filters are repointed;
        one still there was never merged, so the note is dropped.
        """
        if not self.pending:
            return
        merged: dict[str, str] = {}
        never_merged: list[str] = []
        for kind in sorted({entry["kind"] for entry in self.pending.values()}):
            try:
                ids = current_ids(kind)
            except Exception as exc:
                print(f"[warn] Couldn't check earlier {kind} merges for cookbook repoints ({exc}); trying next run.", flush=True)
                continue
            if ids is None:
                continue
            for source_id, entry in self.pending.items():
                if entry["kind"] != kind:
                    continue
                if source_id in ids:
                    never_merged.append(source_id)
                else:
                    merged[source_id] = entry["target_id"]
        self._drop_notes(never_merged)
        if merged:
            print(f"[start] Finishing cookbook repoints for {len(merged)} earlier merge(s) ...", flush=True)
            self._repoint(merged)

    def _repoint(self, merged_ids: dict[str, str]) -> None:
        """Repoint ``merged_ids`` and drop their notes once no filter can still name them."""
        result = self.repoint_cookbooks(merged_ids, executable=True)
        for key, value in result.items():
            self.stats[key] += value
        if not (result["failed"] or result["unchecked"]):
            self._drop_notes(merged_ids)

    def _load_cookbooks(self) -> list[dict[str, Any]]:
        """The cookbooks, read once per run; after a failed read the error is re-raised without asking again."""
        if self._cookbooks_error is not None:
            raise self._cookbooks_error
        if self._cookbooks is None:
            try:
                self._cookbooks = list(self.client.list_cookbooks())
            except requests.RequestException as exc:
                self._cookbooks_error = exc
                raise
        return self._cookbooks

    def repoint_cookbooks(self, merged_ids: dict[str, str], *, executable: bool) -> dict[str, int]:
        """Point cookbook filters that name a merged-away item at the kept one.

        ``unchecked`` counts merged ids whose cookbooks couldn't be read; any
        cookbook filtering on them may still point at a deleted item.
        """
        result = {"repointed": 0, "failed": 0, "unchecked": 0}
        try:
            cookbooks = self._load_cookbooks()
        except requests.RequestException as exc:
            result["unchecked"] = len(merged_ids)
            print(
                f"[error] Could not list cookbooks to repoint filters: {exc}. "
                f"Cookbooks filtering on the {len(merged_ids)} merged item(s) may now match nothing; "
                "the next run tries again.",
                flush=True,
            )
            return result
        for index, cookbook in enumerate(cookbooks):
            original = str(cookbook.get("queryFilterString") or "")
            if _repointed(original, merged_ids) == original:
                continue
            name = cookbook.get("name")
            if not executable:
                print(f"[plan] would repoint cookbook '{name}' to the kept item", flush=True)
                result["repointed"] += 1
                continue
            try:
                # The listing is from the start of the run; the PUT sends the
                # whole cookbook, so it starts from Mealie's copy as it is now.
                fresh = self.client.get_cookbook(str(cookbook["id"]))
                current = str(fresh.get("queryFilterString") or "")
                updated = _repointed(current, merged_ids)
                if updated == current:
                    cookbooks[index] = fresh
                    continue
                self.client.update_cookbook({**fresh, "queryFilterString": updated})
                cookbooks[index] = {**fresh, "queryFilterString": updated}
                result["repointed"] += 1
                print(f"[ok] Repointed cookbook '{name}' to the kept item", flush=True)
            except requests.RequestException as exc:
                result["failed"] += 1
                print(f"[error] repoint cookbook '{name}': {exc}", flush=True)
        return result

    def missing_references(self, current_ids: dict[str, set[str]]) -> list[str]:
        """Cookbook filters naming an id that no longer exists, as readable lines.

        ``current_ids`` maps a filter resource ("tags", "labels", ...) to the
        ids that exist now; other resources aren't checked. A filter like that
        matches nothing for the missing id, so the run reports it.
        """
        try:
            cookbooks = self._load_cookbooks()
        except requests.RequestException:
            return []
        known = {resource: {item.casefold() for item in ids} for resource, ids in current_ids.items()}
        found: list[str] = []
        for cookbook in cookbooks:
            try:
                clauses = parse_cookbook_filter(normalize_query_filter_string(str(cookbook.get("queryFilterString") or "")))
            except CookbookFilterParseError:
                continue
            for clause in clauses:
                ids = known.get(clause.resource)
                if clause.identifier != "id" or ids is None:
                    continue
                noun = _NOUNS.get(clause.resource, clause.resource)
                found += [
                    f"Cookbook '{cookbook.get('name')}' filters on a {noun} that no longer exists ({value})."
                    for value in clause.values
                    if value.casefold() not in ids
                ]
        for line in found:
            print(f"[warn] {line} Edit its filter in Mealie.", flush=True)
        return found


class TaxonomyDuplicatesManager:
    def __init__(
        self,
        client: MealieApiClient,
        *,
        kinds: list[str] | None = None,
        dry_run: bool = False,
        apply: bool = False,
        max_actions: int = 250,
        report_file: Path | str = "reports/taxonomy_duplicates_report.json",
        pending_file: Path | str | None = None,
    ) -> None:
        self.client = client
        self.kinds = list(kinds or KINDS)
        unknown = [kind for kind in self.kinds if kind not in KINDS]
        if unknown:
            raise ValueError(f"Unsupported organizer kind(s): {', '.join(unknown)}")
        self.dry_run = dry_run
        self.apply = apply
        self.max_actions = max(1, int(max_actions))
        self.report_file = Path(report_file)
        self.repointer = CookbookRepointer(client, pending_file)
        self._recipes: list[dict[str, Any]] | None = None

    def _organizer_ids(self, kind: str) -> set[str]:
        return _ids(self.client.get_organizer_items(kind, per_page=1000))

    def build_usage(self, kind: str, items: list[dict[str, Any]]) -> dict[str, int]:
        # Mealie v3.25+ reports an accurate recipeCount for tags and categories.
        if items and all(isinstance(item.get("recipeCount"), int) for item in items):
            return {str(item.get("id") or ""): int(item["recipeCount"]) for item in items}
        # Older servers: count links from recipe summaries instead.
        if self._recipes is None:
            self._recipes = self.client.get_recipes(per_page=1000)
        usage: dict[str, int] = {}
        for recipe in self._recipes:
            for entry in recipe.get(KINDS[kind]) or []:
                if isinstance(entry, dict) and entry.get("id"):
                    entry_id = str(entry["id"])
                    usage[entry_id] = usage.get(entry_id, 0) + 1
        return usage

    def build_merge_plan(
        self, kind: str, items: list[dict[str, Any]], usage: dict[str, int]
    ) -> list[OrganizerMergeAction]:
        plan: list[OrganizerMergeAction] = []
        for (group_id, normalized_name), candidates in build_duplicate_groups(items).items():
            canonical = choose_canonical(candidates, usage)
            target_id = str(canonical.get("id") or "")
            for item in candidates:
                source_id = str(item.get("id") or "")
                if source_id == target_id:
                    continue
                plan.append(
                    OrganizerMergeAction(
                        kind=kind,
                        source_id=source_id,
                        source_name=str(item.get("name") or ""),
                        target_id=target_id,
                        target_name=str(canonical.get("name") or ""),
                        group_id=group_id,
                        normalized_name=normalized_name,
                        source_usage=usage.get(source_id, 0),
                        target_usage=usage.get(target_id, 0),
                    )
                )
        return sorted(plan, key=lambda action: (action.normalized_name, action.group_id, action.source_name, action.source_id))

    def run(self) -> dict[str, Any]:
        executable = self.apply and not self.dry_run
        applied = 0
        failed = 0
        attempted: list[dict[str, Any]] = []
        per_kind: dict[str, dict[str, Any]] = {}

        listed = {kind: self.client.get_organizer_items(kind, per_page=1000) for kind in self.kinds}
        current_ids = {kind: _ids(items) for kind, items in listed.items()}
        if executable:
            self.repointer.resume_pending(
                lambda kind: (current_ids[kind] if kind in current_ids else self._organizer_ids(kind)) if kind in KINDS else None
            )
        for kind in self.kinds:
            items = listed[kind]
            print(f"[start] Scanning {len(items)} {kind} for duplicates ...", flush=True)
            groups = build_duplicate_groups(items)
            usage = self.build_usage(kind, items) if groups else {}
            plan = self.build_merge_plan(kind, items, usage)
            stats: dict[str, Any] = {
                "total": len(items),
                "duplicate_groups": len(groups),
                "merge_candidates": len(plan),
                "applied": 0,
                "failed": 0,
                "merge_supported": None,
            }
            per_kind[kind] = stats

            for idx, action in enumerate(plan, 1):
                if executable and applied >= self.max_actions:
                    break
                entry = {
                    "kind": kind,
                    "source_id": action.source_id,
                    "source_name": action.source_name,
                    "target_id": action.target_id,
                    "target_name": action.target_name,
                    "group_id": action.group_id,
                    "normalized_name": action.normalized_name,
                    "source_usage": action.source_usage,
                    "target_usage": action.target_usage,
                    "mode": "apply" if executable else "plan",
                }
                label = f"{_SINGULAR[kind]} '{action.source_name}' -> '{action.target_name}'"

                if not executable:
                    entry["status"] = "planned"
                    print(
                        f"[plan] {idx}/{len(plan)} would merge {label}"
                        f" ({action.source_usage} -> {action.target_usage} recipes)",
                        flush=True,
                    )
                elif stats["merge_supported"] is False:
                    entry["status"] = "unsupported"
                else:
                    try:
                        self.repointer.merge_and_repoint(
                            kind, action.source_id, action.target_id,
                            lambda: self.client.merge_organizer_item(kind, action.source_id, action.target_id),
                            lambda: self._organizer_ids(kind),
                        )
                        stats["merge_supported"] = True
                        applied += 1
                        stats["applied"] += 1
                        entry["status"] = "merged"
                        print(f"[ok] {stats['applied']}/{len(plan)} merged {label}", flush=True)
                    except requests.HTTPError as exc:
                        if MealieApiClient.is_missing_route(exc):
                            stats["merge_supported"] = False
                            entry["status"] = "unsupported"
                            print(
                                f"[warn] This Mealie server has no POST /organizers/{kind}/merge route "
                                "(added in Mealie v3.25). Upgrade Mealie to merge duplicate "
                                f"{kind}; skipping the remaining {kind} merges.",
                                flush=True,
                            )
                        else:
                            failed += 1
                            stats["failed"] += 1
                            entry["status"] = "failed"
                            entry["error"] = str(exc)
                            print(f"[error] merge {label}: {exc}", flush=True)
                attempted.append(entry)

        # Mealie's merge leaves cookbook filters pointing at the deleted source.
        # A live run repointed them after each merge; a preview counts what it would repoint.
        if not executable:
            planned = {e["source_id"]: e["target_id"] for e in attempted if e.get("status") == "planned"}
            if planned:
                self.repointer.stats = self.repointer.repoint_cookbooks(planned, executable=False)
        cookbooks = self.repointer.stats
        for entry in attempted:
            if entry.get("status") == "merged":
                current_ids[entry["kind"]].discard(entry["source_id"])
        missing = self.repointer.missing_references(current_ids)

        report = {
            "summary": {
                "kinds": self.kinds,
                "cookbooks_repointed": cookbooks.get("repointed", 0),
                "cookbooks_failed": cookbooks.get("failed", 0),
                "cookbooks_unchecked": cookbooks.get("unchecked", 0),
                "cookbook_missing_references": len(missing),
                "duplicate_groups": sum(s["duplicate_groups"] for s in per_kind.values()),
                "merge_candidates_total": sum(s["merge_candidates"] for s in per_kind.values()),
                "actions_attempted": len(attempted),
                "actions_applied": applied,
                "actions_failed": failed,
                "unsupported_kinds": [k for k, s in per_kind.items() if s["merge_supported"] is False],
                "mode": "apply" if executable else "audit",
            },
            "by_kind": per_kind,
            "attempted_actions": attempted,
            "cookbook_missing_references": missing,
        }

        self.report_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.report_file, json.dumps(report, indent=2))
        s = report["summary"]
        print(
            f"[done] {s['merge_candidates_total']} merge candidate(s) across "
            f"{s['duplicate_groups']} group(s) -- {s['actions_applied']} applied ({s['mode']} mode)",
            flush=True,
        )
        summary: dict[str, Any] = {"__title__": "Tag & Category Duplicates"}
        for kind, stats in per_kind.items():
            title = kind.capitalize()
            summary[f"{title} Total"] = stats["total"]
            summary[f"{title} Merge Candidates"] = stats["merge_candidates"]
        summary["Applied"] = s["actions_applied"]
        if s["cookbooks_repointed"] or s["cookbooks_failed"] or s["cookbooks_unchecked"]:
            summary["Cookbooks Repointed"] = s["cookbooks_repointed"]
        if s["cookbooks_failed"]:
            summary["Cookbooks Failed"] = s["cookbooks_failed"]
        if s["cookbooks_unchecked"]:
            summary["Merges Unchecked In Cookbooks"] = s["cookbooks_unchecked"]
        if missing:
            summary["Cookbook Filters On Missing Items"] = len(missing)
        summary["Failed"] = s["actions_failed"]
        if s["unsupported_kinds"]:
            summary["Merge Unsupported"] = ", ".join(s["unsupported_kinds"])
        summary["Mode"] = s["mode"]
        emit_summary(summary)
        return report


def parse_kinds(raw: str) -> list[str]:
    kinds = [item.strip().lower() for item in str(raw or "").split(",") if item.strip()]
    if not kinds:
        raise argparse.ArgumentTypeError("At least one kind is required.")
    unknown = [kind for kind in kinds if kind not in KINDS]
    if unknown:
        raise argparse.ArgumentTypeError(f"Unknown kind(s): {', '.join(unknown)}")
    return list(dict.fromkeys(kinds))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Merge near-duplicate Mealie tags and categories.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    cleanup = subparsers.add_parser("cleanup", help="Audit/apply tag and category merge actions.")
    cleanup.add_argument("--apply", action="store_true", help="Apply merge actions.")
    cleanup.add_argument(
        "--kinds",
        type=parse_kinds,
        default=list(KINDS),
        help="Comma-separated organizer kinds to deduplicate: tags, categories.",
    )
    cleanup.add_argument(
        "--max-actions",
        type=int,
        default=int(env_or_config("MAX_ACTIONS_PER_STAGE", 250, int)),
    )
    cleanup.add_argument("--report-file", default="reports/taxonomy_duplicates_report.json")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command != "cleanup":
        raise RuntimeError(f"Unsupported command: {args.command}")

    dry_run = bool(env_or_config("DRY_RUN", False, to_bool))
    if dry_run:
        print("[start] runtime.dry_run=true (writes disabled; planning only).", flush=True)

    client = MealieApiClient.from_env()
    manager = TaxonomyDuplicatesManager(
        client,
        kinds=args.kinds,
        dry_run=dry_run,
        apply=bool(args.apply),
        max_actions=args.max_actions,
        report_file=resolve_repo_path(args.report_file),
    )
    report = manager.run()
    s = report["summary"]
    return 1 if s["actions_failed"] or s["cookbooks_failed"] or s["cookbooks_unchecked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
