"""Every job's real command, run against a Mealie that records what it's asked (#239).

Each job runs twice: as a preview, which must write nothing, and live, which
must write something. Without the live run, a job that found nothing to do, or
never reached Mealie, would pass the preview check too.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest

from cookdex.recipe_dredger.storage import DredgerStore
from cookdex.webui_server.tasks import TaskRegistry
from tests.mealie_server import GROUP_ID, STAMP, USER_ID, MealieServer

REGISTRY = TaskRegistry()
FIXTURES = Path(__file__).parent / "fixtures"

_ORGANIZE_PLAN = {"organize": {"changes": [
    {"op": "rename", "kind": "tags", "id": "00000000-0000-0000-0000-000000000193", "name": "Soup", "to": "Soups"},
]}}
_WORKFLOW_STEPS = [{"task_id": "mealie-backup", "options": {}}, {"task_id": "slug-repair", "options": {}},
                   {"task_id": "yield-normalize", "options": {}}]

# (job, what is different about this run, its options). Every job has at least one row.
CASES: dict[str, tuple[str, dict]] = {
    "clean-recipes": ("clean-recipes", {}),
    "clean-recipes duplicates": ("clean-recipes", {"run_junk": False, "run_names": False}),
    "clean-recipes junk": ("clean-recipes", {"run_dedup": False, "run_names": False, "strength": "strong"}),
    "clean-recipes names": ("clean-recipes", {"run_dedup": False, "run_junk": False, "force_all": True}),
    "cleanup-duplicates": ("cleanup-duplicates", {}),
    "cleanup-duplicates foods": ("cleanup-duplicates", {"target": "foods"}),
    "cleanup-duplicates units": ("cleanup-duplicates", {"target": "units"}),
    "cleanup-duplicates taxonomy": ("cleanup-duplicates", {"target": "taxonomy"}),
    "data-maintenance": ("data-maintenance", {"stages": "dedup,junk,names,parse,foods,units,yield"}),
    "health-check": ("health-check", {}),
    "ingredient-parse": ("ingredient-parse", {"no_cache": True}),
    "organize-apply": ("organize-apply", {"plan": _ORGANIZE_PLAN}),
    "recipe-dredger": ("recipe-dredger", {}),
    "reimport-recipes": ("reimport-recipes", {"delay": 0}),
    "slug-repair": ("slug-repair", {}),
    "tag-categorize rules": ("tag-categorize", {"method": "rules"}),
    "tag-categorize ai": ("tag-categorize", {"method": "ai", "provider": "chatgpt"}),
    "tag-categorize both": ("tag-categorize", {"method": "both", "provider": "chatgpt"}),
    "workflow": ("workflow", {"steps": _WORKFLOW_STEPS}),
    "yield-normalize": ("yield-normalize", {}),
}
# Jobs with no preview, so nothing to check here; an automation's preview skips them (see "workflow").
NO_PREVIEW = {"mealie-backup", "recipe-restore"}
# Previews with no live run to compare with, and why.
NO_LIVE_RUN = {
    "health-check": "only reads",
    "recipe-dredger": "refuses sites on private addresses, so a test can't serve it one",
}
DB_CASES = ("slug-repair", "tag-categorize rules", "yield-normalize", "health-check")


@dataclass
class Outcome:
    code: int
    log: str
    requests: list
    writes: list
    database: str = ""


def _options(task_id: str, options: dict, live: bool) -> dict:
    if task_id == "workflow":
        return {"workflow": {"id": "a1", "name": "Check", "mode": "apply" if live else "preview", "backup_first": False, **options}}
    keys = {option.key for option in REGISTRY.get(task_id).options}
    extra = {"dry_run": not live, "backup_first": False, "apply_cleanups": live}
    return {**options, **{key: value for key, value in extra.items() if key in keys}}


def _database(folder: Path, server: MealieServer) -> Path:
    path = folder / "mealie.db"
    conn = sqlite3.connect(path)
    conn.executescript((FIXTURES / "mealie_v3_32_sqlite_schema.sql").read_text(encoding="utf-8"))

    def add(table: str, **columns) -> None:
        columns = {key: value.replace("-", "") if key.endswith("id") else value for key, value in columns.items()}
        conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", tuple(columns.values()))

    add("groups", id=GROUP_ID, name="Home", slug="home")
    add("users", id=USER_ID, group_id=GROUP_ID, username="qa", email="qa@example.com")
    for recipe in server.items["recipes"]:
        add("recipes", id=recipe["id"], group_id=GROUP_ID, slug=recipe["slug"], name=recipe["name"], update_at=STAMP,
            name_normalized=recipe["name"].lower(), recipe_yield=recipe["recipeYield"], recipe_servings=recipe["recipeServings"])
    for table in ("tags", "categories"):
        for item in server.items[table]:
            add(table, id=item["id"], group_id=GROUP_ID, name=item["name"], slug=item["slug"])
    conn.commit()
    conn.close()
    return path


def _run(folder: Path, name: str, *, live: bool, database: bool = False) -> Outcome:
    folder.mkdir(parents=True)
    task_id, options = CASES[name]
    execution = REGISTRY.build_execution(task_id, _options(task_id, options, live))
    with MealieServer() as mealie:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("MEALIE_", "OPENAI_", "ANTHROPIC_", "OLLAMA_"))}
        env |= {
            "PYTHONPATH": str(Path(__file__).parents[1] / "src"), "PYTHONIOENCODING": "utf-8",
            "COOKDEX_ROOT": str(folder), "WEB_STATE_DB_PATH": str(folder / "state.db"),
            "MEALIE_URL": mealie.url, "MEALIE_API_KEY": "test",
            "OPENAI_API_KEY": "test", "OPENAI_BASE_URL": f"{mealie.origin}/v1", "CATEGORIZER_PROVIDER": "chatgpt",
        }
        if task_id == "recipe-dredger":
            # Refused for its private address, after Discover has asked Mealie what it already has.
            DredgerStore(folder / "dredger.db").add_site(mealie.origin)
        db_path = _database(folder, mealie) if database else None
        if db_path:
            env["MEALIE_DB_URL"] = f"sqlite:///{db_path}"
        done = subprocess.run(execution.command, env={**env, **execution.env}, cwd=folder, capture_output=True, text=True,
                              encoding="utf-8", timeout=120)
        digest = hashlib.sha256(db_path.read_bytes()).hexdigest() if db_path else ""
        return Outcome(done.returncode, done.stdout + done.stderr, mealie.requests, mealie.writes, digest)


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    """Every run, four at a time: each has its own Mealie and folder, so they can't affect each other."""
    root = tmp_path_factory.mktemp("jobs")
    wanted = [(name, live, False) for name in CASES for live in (False, True) if not (live and name in NO_LIVE_RUN)]
    wanted += [(name, live, True) for name in DB_CASES for live in (False, True) if not (live and name in NO_LIVE_RUN)]

    def run(index: int, case: tuple[str, bool, bool]) -> Outcome:
        name, live, database = case
        return _run(root / str(index), name, live=live, database=database)

    with ThreadPoolExecutor(4) as pool:
        return dict(zip(wanted, pool.map(run, range(len(wanted)), wanted)))


def test_every_job_is_covered() -> None:
    assert {task_id for task_id, _options_ in CASES.values()} == set(REGISTRY.task_ids) - NO_PREVIEW


@pytest.mark.parametrize("name", CASES)
def test_a_preview_reads_mealie_and_writes_nothing(outcomes, name: str) -> None:
    preview = outcomes[name, False, False]
    assert preview.writes == [], preview.log
    assert preview.requests, preview.log
    if name != "recipe-dredger":  # its only source is refused; test_heal_w6_discover.py covers what a preview finds
        assert preview.code == 0, preview.log


@pytest.mark.parametrize("name", [name for name in CASES if name not in NO_LIVE_RUN])
def test_the_same_job_run_live_does_write(outcomes, name: str) -> None:
    live = outcomes[name, True, False]
    assert live.writes, live.log
    assert live.code == 0, live.log


@pytest.mark.parametrize("name", DB_CASES)
def test_a_preview_leaves_the_database_file_unchanged(outcomes, name: str, tmp_path: Path) -> None:
    with MealieServer() as mealie:
        untouched = hashlib.sha256(_database(tmp_path, mealie).read_bytes()).hexdigest()
    preview = outcomes[name, False, True]
    assert preview.code == 0 and preview.writes == [], preview.log
    assert preview.database == untouched, preview.log
    if name not in NO_LIVE_RUN:
        assert outcomes[name, True, True].database != untouched, outcomes[name, True, True].log
