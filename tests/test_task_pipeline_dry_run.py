"""Task testing pipeline.

Iterates over every registered task in dry-run mode and verifies each one:
- builds a valid TaskExecution (no import or logic errors)
- sets DRY_RUN=true in the subprocess environment
- does not flag dangerous_requested
- produces a well-formed Python subprocess command
- wires option values correctly into command flags

No live Mealie connection is needed; these are all build-time assertions.
"""
from __future__ import annotations

import sys

import pytest

from cookdex.webui_server.tasks import TaskRegistry

REGISTRY = TaskRegistry()

ALL_TASK_IDS = REGISTRY.task_ids
# The jobs listed in Tools; the rest run from other pages.
VISIBLE_TASK_IDS = [task_id for task_id in ALL_TASK_IDS if not REGISTRY.get(task_id).hidden]

# The least each job needs to build. Jobs that run from other pages (Organize,
# Recently deleted, Automations) can't build without them.
MINIMAL_OPTIONS: dict[str, dict] = {
    "organize-apply": {"plan": {"organize": {"changes": [{"op": "rename", "kind": "tags", "id": "t1", "name": "Old", "to": "New"}]}}},
    "recipe-restore": {"ids": ["saved-1"]},
    "workflow": {"workflow": {"id": "a1", "name": "Check", "steps": [{"task_id": "slug-repair", "options": {}}]}},
}

# Jobs that change Mealie whenever they run: they have no preview, so they
# always need an owner's approval or confirmation.
ALWAYS_WRITES = {"mealie-backup", "recipe-restore"}

_DRY_RUN_KEYS = {task_id for task_id in ALL_TASK_IDS if any(o.key == "dry_run" for o in REGISTRY.get(task_id).options)}
DRY_RUN_OPTION_TASKS = sorted(_DRY_RUN_KEYS)
_NO_DRY_RUN = set(ALL_TASK_IDS) - _DRY_RUN_KEYS
_APPLY_FLAGS = ("--apply", "--apply-cleanups")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build(task_id: str, options: dict | None = None):
    return REGISTRY.build_execution(task_id, {**MINIMAL_OPTIONS.get(task_id, {}), **(options or {})})


def _assert_dry_run_safe(execution) -> None:
    assert execution.env.get("DRY_RUN") == "true", "DRY_RUN must be 'true'"
    assert execution.dangerous_requested is False, "dry-run must not be dangerous"


def _assert_valid_command(execution) -> None:
    cmd = execution.command
    assert isinstance(cmd, list) and len(cmd) >= 3, "command must be a non-empty list"
    assert cmd[0] == sys.executable, "command must use current Python interpreter"
    assert cmd[1] == "-m", "command must use -m module invocation"
    assert cmd[2], "module name must be non-empty"


# ---------------------------------------------------------------------------
# Core pipeline: every task, default (dry-run) options
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("task_id", ALL_TASK_IDS)
def test_all_tasks_registered(task_id: str) -> None:
    assert task_id in REGISTRY.task_ids


@pytest.mark.parametrize("task_id", ALL_TASK_IDS)
def test_dry_run_defaults_are_safe(task_id: str) -> None:
    """Every job, hidden ones too, built with only what it needs, is a dry run that asks for nothing dangerous."""
    execution = _build(task_id)
    _assert_valid_command(execution)
    if task_id in ALWAYS_WRITES:
        assert execution.dangerous_requested is True
        return
    _assert_dry_run_safe(execution)
    assert execution.pre_commands == []
    assert not any(flag in execution.command for flag in _APPLY_FLAGS)


def test_only_jobs_without_a_preview_always_write() -> None:
    assert ALWAYS_WRITES <= _NO_DRY_RUN
    assert _NO_DRY_RUN - ALWAYS_WRITES == {"health-check", "workflow"}


@pytest.mark.parametrize("task_id", DRY_RUN_OPTION_TASKS)
def test_explicit_dry_run_true_is_safe(task_id: str) -> None:
    execution = _build(task_id, {"dry_run": True})
    _assert_dry_run_safe(execution)
    _assert_valid_command(execution)


@pytest.mark.parametrize("task_id", DRY_RUN_OPTION_TASKS)
def test_explicit_dry_run_false_is_dangerous(task_id: str) -> None:
    execution = _build(task_id, {"dry_run": False})
    assert execution.env.get("DRY_RUN") == "false"
    assert execution.dangerous_requested is True


@pytest.mark.parametrize("task_id", ALL_TASK_IDS)
def test_unknown_options_are_rejected(task_id: str) -> None:
    with pytest.raises(ValueError, match="Unsupported options"):
        _build(task_id, {"__unknown_key__": "value"})


def test_mealie_backup_prune_is_dangerous() -> None:
    execution = _build("mealie-backup", {"keep": 3})
    assert "--prune" in execution.command
    assert execution.dangerous_requested is True


def test_mealie_backup_counts_as_a_change() -> None:
    # Making a backup needs approval for editors, like any other change.
    execution = _build("mealie-backup")
    assert execution.dangerous_requested is True
    assert execution.pre_commands == []  # a backup isn't backed up first


def test_mealie_backup_prune_only_requires_positive_keep() -> None:
    with pytest.raises(ValueError, match="keep.*required"):
        _build("mealie-backup", {"prune_only": True})

    with pytest.raises(ValueError, match="at least 1"):
        _build("mealie-backup", {"prune_only": True, "keep": 0})


# ---------------------------------------------------------------------------
# Metadata completeness
# ---------------------------------------------------------------------------


def test_describe_tasks_returns_all_tasks() -> None:
    descriptions = REGISTRY.describe_tasks()
    visible_ids = {d["task_id"] for d in descriptions if not d["hidden"]}
    hidden_ids = {d["task_id"] for d in descriptions if d["hidden"]}
    assert visible_ids == set(VISIBLE_TASK_IDS)
    # Hidden tasks run from other pages (Organize, Automations), or were replaced
    # (data-maintenance, by automations), and have no catalog guide.
    assert hidden_ids == {"organize-apply", "workflow", "data-maintenance", "recipe-restore"}


def test_task_doc_links_match_registry() -> None:
    """Every task in Tools links to its section of the docs, and no link is stale."""
    import re
    from pathlib import Path

    constants_path = Path(__file__).resolve().parent.parent / "web" / "src" / "constants.js"
    text = constants_path.read_text()
    block_match = re.search(r"const TASK_DOC_PAGES\s*=\s*\{(.+?)\};", text, re.DOTALL)
    assert block_match, "Could not find TASK_DOC_PAGES in constants.js"
    linked_ids = set(re.findall(r'"([^"]+)":\s*"', block_match.group(1)))
    assert linked_ids == set(VISIBLE_TASK_IDS), (
        f"Docs links out of sync with registry. "
        f"Missing links: {set(VISIBLE_TASK_IDS) - linked_ids}. "
        f"Unknown links: {linked_ids - set(VISIBLE_TASK_IDS)}."
    )


@pytest.mark.parametrize("task_id", VISIBLE_TASK_IDS)
def test_task_description_has_required_fields(task_id: str) -> None:
    descriptions = {d["task_id"]: d for d in REGISTRY.describe_tasks()}
    desc = descriptions[task_id]
    assert desc["title"]
    assert desc["description"]
    for opt in desc["options"]:
        assert opt["key"]
        assert opt["label"]
        assert opt["type"] in {"boolean", "string", "integer", "number"}


def test_data_maintenance_marks_advanced_options() -> None:
    descriptions = {d["task_id"]: d for d in REGISTRY.describe_tasks()}
    options = {o["key"]: o for o in descriptions["data-maintenance"]["options"]}
    assert options["dry_run"]["advanced"] is False
    assert options["provider"]["advanced"] is True
    assert options["apply_cleanups"]["advanced"] is False
    assert options["stages"]["advanced"] is False
    assert options["confidence_threshold"]["advanced"] is True


def test_non_power_options_marked_advanced_on_other_tasks() -> None:
    descriptions = {d["task_id"]: d for d in REGISTRY.describe_tasks()}

    clean_opts = {o["key"]: o for o in descriptions["clean-recipes"]["options"]}
    assert clean_opts["reason"]["advanced"] is True
    assert clean_opts["force_all"]["advanced"] is True

    tag_opts = {o["key"]: o for o in descriptions["tag-categorize"]["options"]}
    assert tag_opts["missing_targets"]["advanced"] is False


def test_no_task_offers_a_direct_db_switch() -> None:
    """Tasks use the database on their own once it's connected in Settings."""
    for task in REGISTRY.describe_tasks():
        assert "use_db" not in {o["key"] for o in task["options"]}, task["task_id"]


@pytest.mark.parametrize("task_id", DRY_RUN_OPTION_TASKS)
def test_every_non_audit_task_has_dry_run_option(task_id: str) -> None:
    descriptions = {d["task_id"]: d for d in REGISTRY.describe_tasks()}
    option_keys = {o["key"] for o in descriptions[task_id]["options"]}
    assert "dry_run" in option_keys


@pytest.mark.parametrize("task_id", DRY_RUN_OPTION_TASKS)
def test_dry_run_option_defaults_true(task_id: str) -> None:
    descriptions = {d["task_id"]: d for d in REGISTRY.describe_tasks()}
    dry_run_opt = next(o for o in descriptions[task_id]["options"] if o["key"] == "dry_run")
    assert dry_run_opt["default"] is True


# ---------------------------------------------------------------------------
# Command construction: tag-categorize
# ---------------------------------------------------------------------------


def test_tag_categorize_default_uses_tag_pipeline() -> None:
    execution = _build("tag-categorize")
    assert "cookdex.tag_pipeline" in execution.command


def test_tag_categorize_method_both_uses_tag_pipeline() -> None:
    execution = _build("tag-categorize", {"method": "both"})
    assert "cookdex.tag_pipeline" in execution.command


def test_tag_categorize_method_ai_uses_recipe_categorizer() -> None:
    execution = _build("tag-categorize", {"method": "ai"})
    assert "cookdex.recipe_categorizer" in execution.command


def test_tag_categorize_method_rules_uses_rule_tagger() -> None:
    execution = _build("tag-categorize", {"method": "rules"})
    assert "cookdex.rule_tagger" in execution.command
    assert "--from-taxonomy" in execution.command


def test_tag_categorize_both_provider_flag() -> None:
    execution = _build("tag-categorize", {"method": "both", "provider": "chatgpt"})
    assert "--provider" in execution.command
    idx = execution.command.index("--provider")
    assert execution.command[idx + 1] == "chatgpt"


def test_tag_categorize_ai_provider_flag() -> None:
    execution = _build("tag-categorize", {"method": "ai", "provider": "chatgpt"})
    assert "--provider" in execution.command
    idx = execution.command.index("--provider")
    assert execution.command[idx + 1] == "chatgpt"


def test_tag_categorize_rejects_unknown_provider() -> None:
    # 'openai' is not one of the categorizer's providers; the choices
    # allowlist rejects it before a subprocess is spawned.
    with pytest.raises(ValueError, match="unsupported value"):
        _build("tag-categorize", {"method": "ai", "provider": "openai"})


def test_tag_categorize_rejects_config_file_passthrough() -> None:
    with pytest.raises(ValueError, match="Unsupported options"):
        _build("tag-categorize", {"method": "rules", "config_file": "/etc/passwd"})


def test_data_maintenance_rejects_unknown_stage() -> None:
    with pytest.raises(ValueError, match="unsupported value"):
        _build("data-maintenance", {"stages": ["dedup", "not-a-stage"]})


def test_tag_categorize_ai_empty_provider_omits_flag() -> None:
    execution = _build("tag-categorize", {"method": "ai", "provider": ""})
    assert "--provider" not in execution.command


def test_tag_categorize_rules_dry_run_false_adds_apply() -> None:
    execution = _build("tag-categorize", {"method": "rules", "dry_run": False})
    assert "--apply" in execution.command


def test_tag_categorize_rules_dry_run_true_no_apply() -> None:
    execution = _build("tag-categorize", {"method": "rules", "dry_run": True})
    assert "--apply" not in execution.command


def test_tag_categorize_rules_use_db_flag() -> None:
    execution = _build("tag-categorize", {"method": "rules", "use_db": True})
    assert "--use-db" in execution.command


def test_tag_categorize_rules_use_db_absent_by_default() -> None:
    execution = _build("tag-categorize", {"method": "rules"})
    assert "--use-db" not in execution.command


def test_tag_categorize_rules_missing_targets_defaults_to_skip() -> None:
    execution = _build("tag-categorize", {"method": "rules"})
    assert "--missing-targets" in execution.command
    idx = execution.command.index("--missing-targets")
    assert execution.command[idx + 1] == "skip"


def test_tag_categorize_rules_missing_targets_create() -> None:
    execution = _build("tag-categorize", {"method": "rules", "missing_targets": "create"})
    idx = execution.command.index("--missing-targets")
    assert execution.command[idx + 1] == "create"


def test_tag_categorize_both_use_db_flag() -> None:
    execution = _build("tag-categorize", {"method": "both", "use_db": True})
    assert "--use-db" in execution.command


def test_tag_categorize_both_missing_targets_defaults_to_skip() -> None:
    execution = _build("tag-categorize", {"method": "both"})
    assert "--missing-targets" in execution.command
    idx = execution.command.index("--missing-targets")
    assert execution.command[idx + 1] == "skip"


# ---------------------------------------------------------------------------
# Command construction: clean-recipes
# ---------------------------------------------------------------------------


def test_clean_recipes_default_all_ops_uses_data_maintenance() -> None:
    execution = _build("clean-recipes")
    assert "cookdex.data_maintenance" in execution.command
    assert "--stages" in execution.command
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "dedup,junk,names"


def test_clean_recipes_dedup_only_uses_deduplicator() -> None:
    execution = _build("clean-recipes", {"run_dedup": True, "run_junk": False, "run_names": False})
    assert "cookdex.recipe_deduplicator" in execution.command


def test_clean_recipes_junk_only_uses_junk_filter() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": True, "run_names": False})
    assert "cookdex.recipe_junk_filter" in execution.command


def test_clean_recipes_names_only_uses_name_normalizer() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": False, "run_names": True})
    assert "cookdex.recipe_name_normalizer" in execution.command


def test_clean_recipes_partial_combo_uses_data_maintenance() -> None:
    execution = _build("clean-recipes", {"run_dedup": True, "run_junk": True, "run_names": False})
    assert "cookdex.data_maintenance" in execution.command
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "dedup,junk"


def test_clean_recipes_no_ops_raises() -> None:
    with pytest.raises(ValueError):
        _build("clean-recipes", {"run_dedup": False, "run_junk": False, "run_names": False})


def test_clean_recipes_dedup_only_apply_flag() -> None:
    execution = _build("clean-recipes", {"run_dedup": True, "run_junk": False, "run_names": False, "dry_run": False})
    assert "--apply" in execution.command


def test_clean_recipes_junk_reason_flag() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": True, "run_names": False, "reason": "listicle"})
    assert "--reason" in execution.command
    idx = execution.command.index("--reason")
    assert execution.command[idx + 1] == "listicle"


def test_clean_recipes_junk_no_reason_by_default() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": True, "run_names": False})
    assert "--reason" not in execution.command


def test_clean_recipes_names_force_all_flag() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": False, "run_names": True, "force_all": True})
    assert "--all" in execution.command


def test_clean_recipes_names_no_force_all_by_default() -> None:
    execution = _build("clean-recipes", {"run_dedup": False, "run_junk": False, "run_names": True})
    assert "--all" not in execution.command


def test_clean_recipes_multi_op_apply_cleanups_flag() -> None:
    execution = _build("clean-recipes", {"dry_run": False})
    assert "cookdex.data_maintenance" in execution.command
    assert "--apply-cleanups" in execution.command
    assert execution.dangerous_requested is True


def test_clean_recipes_multi_op_dry_run_no_apply_cleanups() -> None:
    execution = _build("clean-recipes")
    assert "cookdex.data_maintenance" in execution.command
    assert "--apply-cleanups" not in execution.command


# ---------------------------------------------------------------------------
# Command construction: cleanup-duplicates
# ---------------------------------------------------------------------------


def test_cleanup_duplicates_default_both_uses_data_maintenance() -> None:
    execution = _build("cleanup-duplicates")
    assert "cookdex.data_maintenance" in execution.command
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "foods,units"


def test_cleanup_duplicates_foods_uses_foods_manager() -> None:
    execution = _build("cleanup-duplicates", {"target": "foods"})
    assert "cookdex.foods_manager" in execution.command
    assert "cleanup" in execution.command


def test_cleanup_duplicates_units_uses_units_manager() -> None:
    execution = _build("cleanup-duplicates", {"target": "units"})
    assert "cookdex.units_manager" in execution.command
    assert "cleanup" in execution.command


def test_cleanup_duplicates_foods_apply_flag() -> None:
    execution = _build("cleanup-duplicates", {"target": "foods", "dry_run": False})
    assert "--apply" in execution.command
    assert execution.dangerous_requested is True


def test_cleanup_duplicates_units_apply_flag() -> None:
    execution = _build("cleanup-duplicates", {"target": "units", "dry_run": False})
    assert "--apply" in execution.command
    assert execution.dangerous_requested is True


def test_cleanup_duplicates_both_apply_cleanups_flag() -> None:
    execution = _build("cleanup-duplicates", {"target": "both", "dry_run": False})
    assert "--apply-cleanups" in execution.command
    assert execution.dangerous_requested is True


@pytest.mark.parametrize(
    ("target", "kinds"),
    [("taxonomy", "tags,categories"), ("tags", "tags"), ("categories", "categories")],
)
def test_cleanup_duplicates_taxonomy_targets_use_taxonomy_duplicates(target: str, kinds: str) -> None:
    execution = _build("cleanup-duplicates", {"target": target})
    assert "cookdex.taxonomy_duplicates" in execution.command
    idx = execution.command.index("--kinds")
    assert execution.command[idx + 1] == kinds
    assert "--apply" not in execution.command
    assert execution.dangerous_requested is False


def test_cleanup_duplicates_taxonomy_apply_flag() -> None:
    execution = _build("cleanup-duplicates", {"target": "taxonomy", "dry_run": False})
    assert "--apply" in execution.command
    assert execution.env["DRY_RUN"] == "false"
    assert execution.dangerous_requested is True


def test_cleanup_duplicates_rejects_tools_target() -> None:
    with pytest.raises(ValueError, match="unsupported value 'tools'"):
        _build("cleanup-duplicates", {"target": "tools"})


# ---------------------------------------------------------------------------
# Command construction: health-check
# ---------------------------------------------------------------------------


def test_health_check_always_safe() -> None:
    execution = _build("health-check")
    assert execution.env.get("DRY_RUN") == "true"
    assert execution.dangerous_requested is False


def test_health_check_rejects_dry_run_option() -> None:
    with pytest.raises(ValueError, match="Unsupported options"):
        _build("health-check", {"dry_run": False})


def test_health_check_default_uses_data_maintenance() -> None:
    execution = _build("health-check")
    assert "cookdex.data_maintenance" in execution.command
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "quality,audit"


def test_health_check_quality_only_uses_quality_audit() -> None:
    execution = _build("health-check", {"scope_quality": True, "scope_taxonomy": False})
    assert "cookdex.recipe_quality_audit" in execution.command


def test_health_check_taxonomy_only_uses_audit_taxonomy() -> None:
    execution = _build("health-check", {"scope_quality": False, "scope_taxonomy": True})
    assert "cookdex.audit_taxonomy" in execution.command


def test_health_check_no_scope_raises() -> None:
    with pytest.raises(ValueError):
        _build("health-check", {"scope_quality": False, "scope_taxonomy": False})


def test_health_check_quality_use_db_flag() -> None:
    execution = _build("health-check", {"scope_quality": True, "scope_taxonomy": False, "use_db": True})
    assert "--use-db" in execution.command


def test_health_check_quality_nutrition_sample_flag() -> None:
    execution = _build("health-check", {"scope_quality": True, "scope_taxonomy": False, "nutrition_sample": 50})
    assert "--nutrition-sample" in execution.command
    idx = execution.command.index("--nutrition-sample")
    assert execution.command[idx + 1] == "50"


def test_health_check_quality_nutrition_sample_absent_by_default() -> None:
    execution = _build("health-check", {"scope_quality": True, "scope_taxonomy": False})
    assert "--nutrition-sample" not in execution.command


# ---------------------------------------------------------------------------
# Retired: taxonomy-refresh and cookbook-sync
# ---------------------------------------------------------------------------


def test_retired_tasks_are_gone_and_explained() -> None:
    from cookdex.webui_server.tasks import RETIRED_TASKS

    assert set(RETIRED_TASKS) == {"taxonomy-refresh", "cookbook-sync"}
    assert not set(RETIRED_TASKS) & set(REGISTRY.task_ids)
    assert all("Organize" in reason for reason in RETIRED_TASKS.values())


# ---------------------------------------------------------------------------
# Command construction: ingredient-parse
# ---------------------------------------------------------------------------


def test_ingredient_parse_module() -> None:
    execution = _build("ingredient-parse")
    assert "cookdex.ingredient_parser" in execution.command


def test_ingredient_parse_confidence_flag() -> None:
    execution = _build("ingredient-parse", {"confidence_threshold": 75})
    assert "--conf" in execution.command
    idx = execution.command.index("--conf")
    assert execution.command[idx + 1] == "0.75"


def test_ingredient_parse_max_recipes_flag() -> None:
    execution = _build("ingredient-parse", {"max_recipes": 50})
    assert "--max" in execution.command
    idx = execution.command.index("--max")
    assert execution.command[idx + 1] == "50"


def test_ingredient_parse_after_slug_flag() -> None:
    execution = _build("ingredient-parse", {"after_slug": "my-recipe"})
    assert "--after-slug" in execution.command
    idx = execution.command.index("--after-slug")
    assert execution.command[idx + 1] == "my-recipe"


def test_ingredient_parse_parsers_flag() -> None:
    execution = _build("ingredient-parse", {"parsers": "wink,nlp", "parse_locally": False})
    assert "--parsers" in execution.command
    idx = execution.command.index("--parsers")
    assert execution.command[idx + 1] == "wink,nlp"


def test_ingredient_parse_optional_flags_absent_by_default() -> None:
    execution = _build("ingredient-parse")
    for flag in ("--conf", "--max", "--after-slug", "--force-parser"):
        assert flag not in execution.command
    # Parsing in CookDex is on unless turned off.
    assert execution.command[execution.command.index("--parsers") + 1] == "local"


# ---------------------------------------------------------------------------
# Command construction: yield-normalize
# ---------------------------------------------------------------------------


def test_yield_normalize_module() -> None:
    execution = _build("yield-normalize")
    assert "cookdex.yield_normalizer" in execution.command


def test_yield_normalize_dry_run_false_is_dangerous() -> None:
    execution = _build("yield-normalize", {"dry_run": False})
    assert execution.dangerous_requested is True
    assert "--apply" in execution.command


def test_yield_normalize_default_no_apply() -> None:
    execution = _build("yield-normalize")
    assert "--apply" not in execution.command
    assert execution.dangerous_requested is False


def test_yield_normalize_use_db_flag() -> None:
    execution = _build("yield-normalize", {"use_db": True})
    assert "--use-db" in execution.command


def test_yield_normalize_use_db_absent_by_default() -> None:
    execution = _build("yield-normalize")
    assert "--use-db" not in execution.command


# ---------------------------------------------------------------------------
# Command construction: data-maintenance
# ---------------------------------------------------------------------------


def test_data_maintenance_module() -> None:
    execution = _build("data-maintenance")
    assert "cookdex.data_maintenance" in execution.command


def test_data_maintenance_stages_flag() -> None:
    execution = _build("data-maintenance", {"stages": "parse,foods"})
    assert "--stages" in execution.command
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "parse,foods"


def test_data_maintenance_stages_list_joined() -> None:
    execution = _build("data-maintenance", {"stages": ["parse", "foods", "units"]})
    idx = execution.command.index("--stages")
    assert execution.command[idx + 1] == "parse,foods,units"


def test_data_maintenance_continue_on_error_flag() -> None:
    execution = _build("data-maintenance", {"continue_on_error": True})
    assert "--continue-on-error" in execution.command


def test_data_maintenance_continue_on_error_default_absent() -> None:
    execution = _build("data-maintenance")
    assert "--continue-on-error" not in execution.command


def test_data_maintenance_provider_flag() -> None:
    execution = _build("data-maintenance", {"provider": "chatgpt"})
    assert "--provider" in execution.command
    idx = execution.command.index("--provider")
    assert execution.command[idx + 1] == "chatgpt"


def test_data_maintenance_use_db_flag() -> None:
    execution = _build("data-maintenance", {"use_db": True})
    assert "--use-db" in execution.command


def test_data_maintenance_nutrition_sample_flag() -> None:
    execution = _build("data-maintenance", {"nutrition_sample": 50})
    assert "--nutrition-sample" in execution.command
    idx = execution.command.index("--nutrition-sample")
    assert execution.command[idx + 1] == "50"


def test_data_maintenance_junk_reason_flag() -> None:
    execution = _build("data-maintenance", {"reason": "listicle"})
    assert "--junk-reason" in execution.command
    idx = execution.command.index("--junk-reason")
    assert execution.command[idx + 1] == "listicle"


def test_data_maintenance_names_force_all_flag() -> None:
    execution = _build("data-maintenance", {"force_all": True})
    assert "--names-force-all" in execution.command


def test_data_maintenance_parse_confidence_flag() -> None:
    execution = _build("data-maintenance", {"confidence_threshold": 75})
    assert "--parse-conf" in execution.command
    idx = execution.command.index("--parse-conf")
    assert execution.command[idx + 1] == "0.75"


def test_data_maintenance_parse_overrides_flags() -> None:
    execution = _build(
        "data-maintenance",
        {
            "max_recipes": 20,
            "after_slug": "lasagna",
            "parsers": "nlp,openai",
            "force_parser": "nlp",
            "page_size": 150,
            "delay_seconds": 0.25,
            "timeout_seconds": 45,
            "retries": 4,
            "backoff_seconds": 0.5,
        },
    )
    assert "--parse-max" in execution.command
    assert "--parse-after-slug" in execution.command
    assert "--parse-parsers" in execution.command
    assert "--parse-force-parser" in execution.command
    assert "--parse-page-size" in execution.command
    assert "--parse-delay" in execution.command
    assert "--parse-timeout" in execution.command
    assert "--parse-retries" in execution.command
    assert "--parse-backoff" in execution.command


def test_data_maintenance_ignores_the_retired_taxonomy_mode_option() -> None:
    # Saved schedules may still carry it; it's accepted and dropped.
    execution = _build("data-maintenance", {"taxonomy_mode": "replace"})
    assert "--taxonomy-mode" not in execution.command


def test_data_maintenance_apply_cleanups_marks_dangerous() -> None:
    execution = _build("data-maintenance", {"apply_cleanups": True})
    assert execution.dangerous_requested is True
    assert "--apply-cleanups" in execution.command


def test_tag_categorize_can_try_ai_on_a_few_recipes() -> None:
    ai = _build("tag-categorize", {"method": "ai", "max_recipes": 20})
    assert ai.command[-2:] == ["--max-recipes", "20"]
    both = _build("tag-categorize", {"method": "both", "max_recipes": 5})
    assert "--max-recipes" in both.command
    rules = _build("tag-categorize", {"method": "rules", "max_recipes": 5})
    assert "--max-recipes" not in rules.command
    with pytest.raises(ValueError):
        _build("tag-categorize", {"method": "ai", "max_recipes": 0})


def test_tag_categorize_can_fill_only_categories() -> None:
    ai = _build("tag-categorize", {"method": "ai", "fill": "categories", "max_recipes": 20})
    assert "--missing-categories" in ai.command and "--max-recipes" in ai.command
    both = _build("tag-categorize", {"method": "both", "fill": "tags"})
    assert "--missing-tags" in both.command
    with pytest.raises(ValueError):
        _build("tag-categorize", {"method": "ai", "fill": "everything"})
