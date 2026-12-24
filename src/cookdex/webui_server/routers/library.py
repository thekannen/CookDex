"""Library home: a score and a list of what needs attention.

Everything here is assembled from runs CookDex already has: the latest Health
Check, the latest Clean Recipe Library preview, and the latest tag/category
duplicate preview. ``POST /library/scan`` queues those three read-only runs.
Nothing on this router writes to Mealie.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import kept as kept_store
from ..deps import Services, build_runtime_env, require_editor_session, require_services
from ..rate_limit import ActionRateLimiter

router = APIRouter(tags=["library"])
_scan_limiter = ActionRateLimiter(max_per_minute=6)

SCAN_TASKS: dict[str, dict[str, Any]] = {
    "health-check": {},
    "clean-recipes": {"dry_run": True},
    "cleanup-duplicates": {"dry_run": True, "target": "taxonomy"},
}
ACTIVE = {"queued", "running"}
# What each scan step is called while it runs.
SCAN_STEP_TITLES = {
    "health-check": "Checking recipe details",
    "clean-recipes": "Looking for duplicates, non-recipes and messy names",
    "cleanup-duplicates": "Comparing tags and categories",
}

# Coverage dimensions that feed the score: things CookDex can help fix.
SCORE_DIMENSIONS = ("category", "tags", "ingredients", "yield")


# Which job modules report for each scan step, to pick a step's results out
# of an automation run that ran several jobs.
STEP_SOURCES = {
    "health-check": {"cookdex.recipe_quality_audit", "cookdex.audit_taxonomy"},
    "clean-recipes": {"cookdex.recipe_deduplicator", "cookdex.recipe_junk_filter", "cookdex.recipe_name_normalizer"},
    "cleanup-duplicates": {"cookdex.taxonomy_duplicates"},
}


def _workflow(run: dict[str, Any]) -> dict[str, Any] | None:
    spec = (run.get("options") or {}).get("workflow") if run.get("task_id") == "workflow" else None
    return spec if isinstance(spec, dict) else None


def _is_preview(run: dict[str, Any]) -> bool:
    spec = _workflow(run)
    if spec is not None:
        return spec.get("mode") != "apply"
    options = run.get("options") or {}
    return options.get("dry_run", True) is not False and not options.get("apply_cleanups")


def _runs_task(run: dict[str, Any], task_id: str) -> bool:
    """Whether *run* ran *task_id*, on its own or as a step of an automation."""
    if run.get("task_id") == task_id:
        return True
    spec = _workflow(run)
    return bool(spec) and any(step.get("task_id") == task_id for step in spec.get("steps") or [])


# Which preview groups each Clean Recipe Library operation finds.
CLEANUP_OPERATIONS = {"run_dedup": ("duplicate",), "run_junk": ("junk", "review"), "run_names": ("rename", "name_clash")}
# Clean Up Duplicates targets that look at tags or categories ("both" is foods and units).
TAXONOMY_TARGETS = {"taxonomy", "tags", "categories"}


def _task_options(run: dict[str, Any], task_id: str) -> dict[str, Any]:
    """The options *task_id* ran with in *run*, on its own or as an automation step."""
    spec = _workflow(run)
    if spec is None:
        return run.get("options") or {}
    step = next((s for s in spec.get("steps") or [] if s.get("task_id") == task_id), None)
    return (step or {}).get("options") or {}


def _latest(
    runs: list[dict[str, Any]],
    task_id: str,
    *,
    preview: bool | None = None,
    covers: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """The newest succeeded run of *task_id*; *covers* picks by the options it ran with."""
    for run in runs:  # newest first
        if not _runs_task(run, task_id) or run.get("status") != "succeeded":
            continue
        if preview is not None and _is_preview(run) != preview:
            continue
        if covers is not None and not covers(_task_options(run, task_id)):
            continue
        return run
    return None


def _results(services: Services, run: dict[str, Any] | None, task_id: str) -> list[dict[str, Any]] | None:
    """A run's results; for an automation, only those of the *task_id* step."""
    if run is None:
        return None
    results = services.state.get_run_results(str(run["run_id"])) or []
    if _workflow(run) is None:
        return results
    sources = STEP_SOURCES.get(task_id, set())
    return [entry for entry in results if entry.get("source") in sources]


def _latest_any(runs: list[dict[str, Any]], task_id: str) -> dict[str, Any] | None:
    """The newest run of *task_id*, whatever its status."""
    return next((run for run in runs if run.get("task_id") == task_id), None)


def _summary(results: list[dict[str, Any]] | None, title: str) -> dict[str, Any]:
    for entry in results or []:
        summary = entry.get("summary")
        if isinstance(summary, dict) and summary.get("__title__") == title:
            return summary
    return {}


def _cleanup_items(
    results: list[dict[str, Any]] | None, kept: dict[str, dict[str, Any]] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Planned cleanup items from a preview, by kind. Later entries win.

    Recipes someone chose to leave as they are are left out, unless they've
    changed in Mealie since."""
    deletes: dict[str, dict[str, Any]] = {}
    renames: dict[str, dict[str, Any]] = {}
    for entry in results or []:
        for item in entry.get("items") or []:
            if not isinstance(item, dict) or item.get("status") != "planned" or not item.get("slug"):
                continue
            if kept and kept_store.covers(item, kept):
                continue
            if entry.get("kind") == "recipe_delete":
                deletes[item["slug"]] = item
            elif entry.get("kind") == "recipe_rename":
                renames[item["slug"]] = item
    # A cleaned-up name another recipe already has can't be applied as it is
    # (Mealie won't give two recipes one name), so it's kept apart from the rest.
    grouped: dict[str, list[dict[str, Any]]] = {
        "junk": [], "review": [], "duplicate": [],
        "rename": [item for item in renames.values() if not item.get("conflict")],
        "name_clash": [item for item in renames.values() if item.get("conflict")],
    }
    for item in deletes.values():
        grouped[item.get("group") if item.get("group") in grouped else "junk"].append(item)
    return grouped


def _quality_report(services: Services) -> dict[str, Any]:
    path = services.settings.config_root / "reports" / "quality_audit_report.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Coverage dimensions whose recipes the Library can list.
LISTABLE_DIMENSIONS = ("category", "ingredients", "yield")
MISSING_REPORT_NAME = "quality_audit_missing.json"


def _missing_report(services: Services) -> dict[str, Any] | None:
    """Every recipe missing each dimension, from the latest Health Check."""
    path = services.settings.config_root / "reports" / MISSING_REPORT_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("missing"), dict) else None


def _score(coverage: dict[str, Any]) -> dict[str, Any] | None:
    parts = []
    for key in SCORE_DIMENSIONS:
        dim = coverage.get(key)
        if isinstance(dim, dict) and "pct_have" in dim:
            parts.append({"key": key, "percent": round(float(dim["pct_have"]))})
    if not parts:
        return None
    value = round(sum(p["percent"] for p in parts) / len(parts))
    if value >= 80:
        label = "In great shape"
    elif value >= 60:
        label = "In good shape"
    elif value >= 40:
        label = "In fair shape"
    else:
        label = "Needs attention"
    return {"value": value, "label": label, "parts": parts}


def _examples(items: list[dict[str, Any]], key: str = "name", limit: int = 3) -> list[str]:
    return [str(item.get(key) or item.get("slug")) for item in items[:limit]]


def build_library(services: Services) -> dict[str, Any]:
    runtime_env = build_runtime_env(services.state, services.cipher)
    connected = bool(runtime_env.get("MEALIE_URL", "").strip() and runtime_env.get("MEALIE_API_KEY", "").strip())
    runs = services.state.list_runs(limit=300)
    scanning = any(run.get("task_id") in SCAN_TASKS and run.get("status") in ACTIVE for run in runs)
    scan_steps = []
    if scanning:
        for task_id in SCAN_TASKS:
            run = _latest_any(runs, task_id)
            if run is not None:
                scan_steps.append({
                    "task_id": task_id,
                    "run_id": run.get("run_id"),
                    "title": SCAN_STEP_TITLES[task_id],
                    "status": run.get("status"),
                    "progress": services.runner.progress(str(run["run_id"])) if run.get("status") == "running" else None,
                    "waiting": services.runner.waiting(str(run["run_id"])) if run.get("status") == "queued" else None,
                })
        # A step waiting for the scan's own earlier step says only "Waiting".
        own = {step["run_id"] for step in scan_steps}
        for step in scan_steps:
            if step["waiting"] and step["waiting"].get("run_id") in own:
                step["waiting"] = None

    health = _latest(runs, "health-check")
    health_results = _results(services, health, "health-check")
    quality_summary = _summary(health_results, "Quality Audit")
    taxonomy_summary = _summary(health_results, "Taxonomy Audit")
    report = _quality_report(services)
    coverage = report.get("dimension_coverage") if isinstance(report.get("dimension_coverage"), dict) else {}

    findings: list[dict[str, Any]] = []
    # Scans from before this list existed have no file; a new scan adds it.
    can_list = (services.settings.config_root / "reports" / MISSING_REPORT_NAME).is_file()

    # Each cleanup finding comes from the latest preview that ran its operation
    # (a names-only preview says nothing about duplicates), unless a live
    # cleanup with that operation ran after it: then those items may already
    # be gone, so ask for a new scan.
    kept = kept_store.all_kept(services.state)
    grouped: dict[str, list[dict[str, Any]]] = {group: [] for groups in CLEANUP_OPERATIONS.values() for group in groups}
    group_run: dict[str, str] = {}
    items_by_run: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for option, groups in CLEANUP_OPERATIONS.items():
        def covers(options: dict[str, Any], option: str = option) -> bool:
            return options.get(option, True) is not False

        preview = _latest(runs, "clean-recipes", preview=True, covers=covers)
        live = _latest(runs, "clean-recipes", preview=False, covers=covers)
        # ">=": runs started in the same clock tick (Windows timers are coarse)
        # count as stale, since showing findings a cleanup already acted on is worse.
        if preview is None or (live and str(live.get("created_at")) >= str(preview.get("created_at"))):
            continue
        run_id = str(preview["run_id"])
        if run_id not in items_by_run:  # one preview usually ran all three
            items_by_run[run_id] = _cleanup_items(_results(services, preview, "clean-recipes"), kept)
        items = items_by_run[run_id]
        for group in groups:
            grouped[group] = items[group]
            group_run[group] = run_id
    cleanup_scanned = bool(group_run)
    if cleanup_scanned:
        def review(group: str, label: str) -> dict[str, Any]:
            return {"type": "review", "run_id": group_run[group], "groups": [group], "label": label}

        if grouped["junk"]:
            findings.append({
                "id": "not-recipes", "severity": "high", "count": len(grouped["junk"]),
                "title": "{n} entries aren't recipes", "title_one": "1 entry isn't a recipe",
                "detail": "No ingredients and no usable steps.",
                "examples": _examples(grouped["junk"]),
                "action": review("junk", "Review"),
            })
        if grouped["duplicate"]:
            findings.append({
                "id": "duplicates", "severity": "high", "count": len(grouped["duplicate"]),
                "title": "{n} duplicate recipes", "title_one": "1 duplicate recipe",
                "detail": "Same source as another recipe. The most complete copy is kept, and removed ones can be restored.",
                "examples": _examples(grouped["duplicate"]),
                "action": review("duplicate", "Review"),
            })
        if grouped["review"]:
            findings.append({
                "id": "your-call", "severity": "medium", "count": len(grouped["review"]),
                "title": "{n} entries might not be recipes", "title_one": "1 entry might not be a recipe",
                "detail": "Nothing is removed unless you choose to. A stronger setting on Clean up the recipe list removes the clearest ones for you.",
                "examples": _examples(grouped["review"]),
                "action": review("review", "Decide"),
            })
        if grouped["rename"]:
            findings.append({
                "id": "names", "severity": "medium", "count": len(grouped["rename"]),
                "title": "{n} names could be cleaner", "title_one": "1 name could be cleaner",
                "detail": "Web-address names, shouting and SEO extras like \"| Easy Homemade …\". Cleaned-up names are suggested, and you can edit them first.",
                "examples": [f"{i.get('old_name')} → {i.get('new_name')}" for i in grouped["rename"][:2]],
                "action": review("rename", "Review"),
            })
        if grouped["name_clash"]:
            findings.append({
                "id": "name-clashes", "severity": "low", "count": len(grouped["name_clash"]),
                "title": "{n} cleaned-up names would match another recipe",
                "title_one": "1 cleaned-up name would match another recipe",
                "detail": "These are often the same dish imported twice. Look them over, or give one a name of its own before applying.",
                "examples": [f"{i.get('old_name')} → {i.get('new_name')}" for i in grouped["name_clash"][:2]],
                "action": review("name_clash", "Look over"),
            })

    taxonomy = _latest(
        runs, "cleanup-duplicates", preview=True,
        covers=lambda options: str(options.get("target") or "both") in TAXONOMY_TARGETS,
    )
    if taxonomy:
        summary = _summary(_results(services, taxonomy, "cleanup-duplicates"), "Tag & Category Duplicates")
        count = int(summary.get("Tags Merge Candidates") or 0) + int(summary.get("Categories Merge Candidates") or 0)
        if count:
            findings.append({
                "id": "taxonomy-duplicates", "severity": "medium", "count": count,
                "title": "{n} near-duplicate tags and categories", "title_one": "1 near-duplicate tag or category",
                "detail": "Like \"salads\" and \"Salad\". Merging moves their recipes to one spelling.",
                "examples": [],
                "action": {"type": "task", "task_id": "cleanup-duplicates", "options": {"target": "taxonomy"}, "label": "Merge"},
            })

    for key, task_id, title, title_one, detail, label in (
        ("category", "tag-categorize", "{n} recipes have no category", "1 recipe has no category",
         "Categories make recipes easy to browse in Mealie. Rules can suggest them from your tag names.", "Suggest"),
        ("ingredients", "ingredient-parse", "{n} recipes have ingredients that aren't linked to foods",
         "1 recipe has ingredients that aren't linked to foods",
         "Linked ingredients power Mealie's shopping lists and ingredient search.", "Parse"),
        # These have no servings or yield text at all, so the yield job has nothing
        # to fill them in from (it only fixes text and number that disagree).
        ("yield", "", "{n} recipes are missing servings", "1 recipe is missing servings",
         "Their pages didn't say how many they make, so CookDex can't fill it in. Set servings in Mealie to let it scale them.", ""),
    ):
        dim = coverage.get(key) if isinstance(coverage, dict) else None
        missing = int((dim or {}).get("missing") or 0)
        if not missing:
            continue
        action: dict[str, Any] | None = {"type": "task", "task_id": task_id, "label": label,
                                         **({"options": {"fill": "categories"}} if key == "category" else {})} if task_id else None
        if key == "category" and taxonomy_summary and not int(taxonomy_summary.get("Categories") or 0):
            # Rules are made from category names, so with none there's nothing to match.
            detail = "There are no categories yet. Start with a set like meal types or cuisines, then suggest them for these recipes."
            action = {"type": "page", "page": "organize", "label": "Pick a starter set"}
        findings.append({
            "id": f"missing-{key}", "severity": "low", "count": missing,
            "title": title, "title_one": title_one, "detail": detail, "examples": [],
            "action": action,
            "list": key if can_list and key in LISTABLE_DIMENSIONS else None,
        })

    total = int(quality_summary.get("Total Recipes") or (report.get("summary") or {}).get("total") or 0)
    return {
        "connected": connected,
        "scanning": scanning,
        "scan_steps": scan_steps,
        "last_scanned_at": health.get("finished_at") if health else None,
        # The detailed report is a file under reports/; if it's gone (a volume
        # that wasn't kept), findings can't be trusted, so ask for a new scan.
        "needs_scan": health is None or not cleanup_scanned or (health is not None and not coverage),
        "recipes": total,
        "score": _score(coverage),
        "findings": findings,
        # Recipes left as they are, with when each last changed, so the review
        # can hide them too (a changed one shows again).
        "kept": kept_store.job_env(services.state),
    }


@router.get("/library")
def get_library(
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    return build_library(services)


class KeptItem(BaseModel):
    slug: str = Field(min_length=1, max_length=300)
    name: str = Field(default="", max_length=500)
    kind: str = Field(default="", max_length=40)
    updated_at: str = Field(default="", max_length=60)


class KeepRequest(BaseModel):
    items: list[KeptItem] = Field(default_factory=list, max_length=5000)


class ForgetRequest(BaseModel):
    slugs: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=5000)


@router.get("/library/kept")
def list_kept(
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """Recipes left as they are, newest first."""
    items = [{"slug": slug, **entry} for slug, entry in kept_store.all_kept(services.state).items()]
    items.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    return {"items": items}


@router.post("/library/kept")
def keep_recipes(
    payload: KeepRequest,
    session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """Leave these recipes as they are: cleanups skip them until they change in Mealie."""
    mealie_url = str(build_runtime_env(services.state, services.cipher).get("MEALIE_URL") or "")
    added = kept_store.keep(services.state, [item.model_dump() for item in payload.items], str(session["username"]), mealie_url)
    return {"kept": added}


@router.post("/library/kept/forget")
def forget_kept(
    payload: ForgetRequest,
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """Check these recipes again on the next scan."""
    return {"forgotten": kept_store.forget(services.state, payload.slugs)}


@router.get("/library/missing/{dimension}")
def get_missing(
    dimension: str,
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """The recipes the latest Health Check found missing *dimension*, with a
    link to each in Mealie when the scan could work one out."""
    if dimension not in LISTABLE_DIMENSIONS:
        raise HTTPException(status_code=404, detail="Unknown list.")
    data = _missing_report(services)
    if data is None:
        raise HTTPException(status_code=404, detail="Scan your library again to see this list.")
    link = str(data.get("recipe_link") or "")
    if not link.startswith(("http://", "https://")):
        link = ""
    recipes = []
    for item in data["missing"].get(dimension) or []:
        if not isinstance(item, dict) or not item.get("slug"):
            continue
        slug = str(item["slug"])
        recipes.append({
            "slug": slug,
            "name": str(item.get("name") or slug),
            "url": f"{link}{quote(slug)}" if link else None,
        })
    return {"dimension": dimension, "count": len(recipes), "recipes": recipes}


@router.post("/library/scan", status_code=202)
def scan_library(
    session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    """Queue the read-only runs the Library is built from."""
    _scan_limiter.check(session["username"])
    runs = services.state.list_runs(limit=100)
    active = {run["task_id"]: run["run_id"] for run in runs if run.get("status") in ACTIVE}
    queued: dict[str, str] = {}
    for task_id, options in SCAN_TASKS.items():
        if task_id in active:
            queued[task_id] = active[task_id]
            continue
        run = services.runner.enqueue(task_id=task_id, options=dict(options), triggered_by=str(session["username"]))
        queued[task_id] = run["run_id"]
    return {"runs": queued}
