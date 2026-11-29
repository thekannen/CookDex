from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from .api_client import MealieApiClient
from .config import (
    env_or_config,
    require_int,
    resolve_mealie_api_key,
    resolve_mealie_url,
    resolve_repo_path,
    to_bool,
)
from .merge_checkpoint import MergeCheckpointMixin
from .reporting import emit_summary
from .taxonomy_duplicates import PENDING_REPOINTS, CookbookRepointer


@dataclass
class FoodMergeAction:
    source_id: str
    source_name: str
    target_id: str
    target_name: str
    group_id: str
    normalized_name: str


class FoodsCleanupManager(MergeCheckpointMixin):
    def __init__(
        self,
        client: MealieApiClient,
        *,
        dry_run: bool = False,
        apply: bool = False,
        max_actions: int = 250,
        report_file: Path | str = "reports/foods_cleanup_report.json",
        checkpoint_dir: Path | str = "cache/maintenance",
        allow_fuzzy: bool = False,
    ) -> None:
        self.client = client
        self.dry_run = dry_run
        self.apply = apply
        self.max_actions = max(1, int(max_actions))
        self.report_file = Path(report_file)
        self.checkpoint_dir = Path(checkpoint_dir)
        self.allow_fuzzy = allow_fuzzy
        self.checkpoint_path = self.checkpoint_dir / "foods_cleanup_checkpoint.json"

    def build_duplicate_groups(self, foods: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for food in foods:
            food_id = str(food.get("id") or "").strip()
            name = str(food.get("name") or "").strip()
            if not food_id or not name:
                continue
            group_id = str(food.get("groupId") or "").strip()
            normalized = self.normalize_name(name)
            if not normalized:
                continue
            key = (group_id, normalized)
            groups.setdefault(key, []).append(food)
        return {key: value for key, value in groups.items() if len(value) > 1}

    @staticmethod
    def choose_canonical(candidates: list[dict[str, Any]]) -> dict[str, Any]:
        """The food with the lowest id: Mealie's food list says nothing about use."""
        return min(candidates, key=lambda item: str(item.get("id") or ""))

    def build_merge_plan(self, foods: list[dict[str, Any]]) -> list[FoodMergeAction]:
        plan: list[FoodMergeAction] = []
        for (group_id, normalized_name), candidates in self.build_duplicate_groups(foods).items():
            canonical = self.choose_canonical(candidates)
            target_id = str(canonical.get("id") or "")
            for item in candidates:
                source_id = str(item.get("id") or "")
                if source_id == target_id:
                    continue
                plan.append(
                    FoodMergeAction(
                        source_id=source_id,
                        source_name=str(item.get("name") or ""),
                        target_id=target_id,
                        target_name=str(canonical.get("name") or ""),
                        group_id=group_id,
                        normalized_name=normalized_name,
                    )
                )
        return sorted(plan, key=lambda action: (action.normalized_name, action.group_id, action.source_id))

    def build_fuzzy_candidates(self, foods: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.allow_fuzzy:
            return []
        by_group: dict[str, list[dict[str, Any]]] = {}
        for food in foods:
            name = str(food.get("name") or "").strip()
            food_id = str(food.get("id") or "").strip()
            if not name or not food_id:
                continue
            group_id = str(food.get("groupId") or "").strip()
            by_group.setdefault(group_id, []).append(food)

        results: list[dict[str, Any]] = []
        for group_id, values in by_group.items():
            normalized_pairs = [
                (str(item.get("id") or ""), str(item.get("name") or ""), self.normalize_name(str(item.get("name") or "")))
                for item in values
            ]
            for i in range(len(normalized_pairs)):
                id_a, name_a, norm_a = normalized_pairs[i]
                if not norm_a:
                    continue
                for j in range(i + 1, len(normalized_pairs)):
                    id_b, name_b, norm_b = normalized_pairs[j]
                    if not norm_b or norm_a == norm_b:
                        continue
                    score = fuzz.token_sort_ratio(norm_a, norm_b, score_cutoff=92.0)
                    if score:
                        results.append(
                            {
                                "group_id": group_id,
                                "food_a_id": id_a,
                                "food_a_name": name_a,
                                "food_b_id": id_b,
                                "food_b_name": name_b,
                                "similarity": round(score / 100.0, 4),
                            }
                        )
        return sorted(results, key=lambda item: (-item["similarity"], item["food_a_name"], item["food_b_name"]))

    def run(self) -> dict[str, Any]:
        foods = self.client.list_foods(per_page=1000)
        print(f"[start] Scanning {len(foods)} foods for duplicates ...", flush=True)

        dup_groups = self.build_duplicate_groups(foods)
        num_groups = len(dup_groups)

        # Mealie's recipe list carries no ingredients, so it can't say which
        # food is used most, and counting each food would mean a request per
        # food. The kept food is the one with the lowest id; say so.
        if dup_groups:
            print(
                "[info] In each group of duplicates the food with the lowest id is kept; "
                "CookDex doesn't count how many recipes use each one.",
                flush=True,
            )

        plan = self.build_merge_plan(foods)
        fuzzy_candidates = self.build_fuzzy_candidates(foods)

        checkpoint = self.load_checkpoint()
        applied = 0
        failed = 0
        skipped_checkpoint = 0
        applied_source_ids = set(checkpoint)
        attempted: list[dict[str, Any]] = []
        total_plan = len(plan)

        executable = self.apply and not self.dry_run
        # Cookbook filters can name foods; keep them on the kept food.
        repointer = CookbookRepointer(self.client, self.checkpoint_dir / PENDING_REPOINTS) if executable else None
        if repointer is not None:
            food_ids = {str(food.get("id") or "") for food in foods}
            repointer.resume_pending(lambda kind: food_ids if kind == "foods" else None)
        for idx, action in enumerate(plan, 1):
            if action.source_id in checkpoint:
                skipped_checkpoint += 1
                continue
            if executable and applied >= self.max_actions:
                break

            entry = {
                "source_id": action.source_id,
                "source_name": action.source_name,
                "target_id": action.target_id,
                "target_name": action.target_name,
                "group_id": action.group_id,
                "normalized_name": action.normalized_name,
                "mode": "apply" if executable else "plan",
            }

            if executable:
                try:
                    repointer.merge_and_repoint(
                        "foods", action.source_id, action.target_id,
                        lambda: self.client.merge_food(action.source_id, action.target_id),
                        lambda: {str(food.get("id") or "") for food in self.client.list_foods(per_page=1000)},
                    )
                    applied += 1
                    applied_source_ids.add(action.source_id)
                    entry["status"] = "merged"
                    self.save_checkpoint(applied_source_ids)
                    print(
                        f"[ok] {applied}/{total_plan} merged '{action.source_name}'"
                        f" -> '{action.target_name}'",
                        flush=True,
                    )
                except Exception as exc:
                    failed += 1
                    entry["status"] = "failed"
                    entry["error"] = str(exc)
                    print(
                        f"[error] merge '{action.source_name}'"
                        f" -> '{action.target_name}': {exc}",
                        flush=True,
                    )
            else:
                entry["status"] = "planned"
                print(
                    f"[plan] {idx}/{total_plan} would merge '{action.source_name}'"
                    f" -> '{action.target_name}'",
                    flush=True,
                )
            attempted.append(entry)

        report = {
            "summary": {
                "foods_total": len(foods),
                "duplicate_groups": num_groups,
                "merge_candidates_total": total_plan,
                "actions_attempted": len(attempted),
                "actions_applied": applied,
                "actions_failed": failed,
                "checkpoint_skipped": skipped_checkpoint,
                **{f"cookbooks_{key}": value for key, value in (repointer.stats if repointer else {}).items()},
                "mode": "apply" if executable else "audit",
                "allow_fuzzy": self.allow_fuzzy,
            },
            "attempted_actions": attempted,
            "fuzzy_candidates": fuzzy_candidates,
            "checkpoint_file": str(self.checkpoint_path),
        }

        self.report_file.parent.mkdir(parents=True, exist_ok=True)
        self.report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
        s = report["summary"]
        print(
            f"[done] {s['merge_candidates_total']} merge candidate(s) across "
            f"{s['duplicate_groups']} group(s) -- {s['actions_applied']} applied ({s['mode']} mode)",
            flush=True,
        )
        emit_summary({
            "__title__": "Foods Cleanup",
            "Foods Total": s["foods_total"],
            "Duplicate Groups": s["duplicate_groups"],
            "Merge Candidates": s["merge_candidates_total"],
            "Applied": s["actions_applied"],
            "Failed": s["actions_failed"],
            "Skipped (checkpoint)": s["checkpoint_skipped"],
            **({"Cookbooks Repointed": s["cookbooks_repointed"]} if s.get("cookbooks_repointed") else {}),
            **({"Cookbooks Failed": s["cookbooks_failed"]} if s.get("cookbooks_failed") else {}),
            **({"Merges Unchecked In Cookbooks": s["cookbooks_unchecked"]} if s.get("cookbooks_unchecked") else {}),
            "Mode": s["mode"],
        })
        return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mealie foods cleanup manager.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    cleanup = subparsers.add_parser("cleanup", help="Audit/apply foods dedupe merge actions.")
    cleanup.add_argument("--apply", action="store_true", help="Apply merge actions.")
    cleanup.add_argument(
        "--max-actions",
        type=int,
        default=require_int(
            env_or_config("MAX_ACTIONS_PER_STAGE", "maintenance.max_actions_per_stage", 250, int),
            "maintenance.max_actions_per_stage",
        ),
    )
    cleanup.add_argument(
        "--report-file",
        default=str(env_or_config("FOODS_REPORT_FILE", "foods.report_file", "reports/foods_cleanup_report.json")),
    )
    cleanup.add_argument(
        "--checkpoint-dir",
        default=str(env_or_config("CHECKPOINT_DIR", "maintenance.checkpoint_dir", "cache/maintenance")),
    )
    cleanup.add_argument(
        "--allow-fuzzy",
        action="store_true",
        default=bool(env_or_config("FOODS_ALLOW_FUZZY", "foods.allow_fuzzy", False, to_bool)),
        help="Report fuzzy candidates in addition to exact duplicates.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command != "cleanup":
        raise RuntimeError(f"Unsupported command: {args.command}")

    dry_run = bool(env_or_config("DRY_RUN", "runtime.dry_run", False, to_bool))
    if dry_run:
        print("[start] runtime.dry_run=true (writes disabled; planning only).", flush=True)

    client = MealieApiClient(
        base_url=resolve_mealie_url(),
        api_key=resolve_mealie_api_key(required=True),
        timeout_seconds=60,
        retries=3,
        backoff_seconds=0.4,
    )

    manager = FoodsCleanupManager(
        client,
        dry_run=dry_run,
        apply=bool(args.apply),
        max_actions=require_int(args.max_actions, "--max-actions"),
        report_file=resolve_repo_path(args.report_file),
        checkpoint_dir=resolve_repo_path(args.checkpoint_dir),
        allow_fuzzy=bool(args.allow_fuzzy),
    )
    report = manager.run()
    s = report["summary"]
    # A cookbook left on a merged-away food is a failure too, as in the other merge jobs.
    return 1 if s["actions_failed"] or s.get("cookbooks_failed") or s.get("cookbooks_unchecked") else 0


if __name__ == "__main__":
    raise SystemExit(main())
