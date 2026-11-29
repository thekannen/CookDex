"""The four jobs that used to write when run with no flags now preview.

Each is checked two ways: with an empty environment and no flags it previews,
and the command and environment the web UI builds still applies or previews as
asked.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from cookdex import data_maintenance, ingredient_parser, recipe_categorizer, rule_tagger, tag_pipeline
from cookdex.recipe_dredger import __main__ as dredger_main
from cookdex.webui_server.tasks import TaskRegistry


class _Seen(Exception):
    """Raised by a fake worker once it knows whether the job would write."""

    def __init__(self, dry_run: bool) -> None:
        super().__init__(dry_run)
        self.dry_run = dry_run


def _stop(dry_run: bool):
    raise _Seen(dry_run)


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setenv("MEALIE_URL", "http://127.0.0.1:1/api")
    monkeypatch.setenv("MEALIE_API_KEY", "test-token")


def _ingredient_parser(monkeypatch, argv: list[str]) -> bool:
    monkeypatch.setattr(ingredient_parser, "run_parser", lambda _client, config: _stop(config.dry_run))
    monkeypatch.setattr(sys, "argv", ["ingredient_parser", *argv])
    with pytest.raises(_Seen) as seen:
        ingredient_parser.main()
    return seen.value.dry_run


def _categorizer(monkeypatch, argv: list[str]) -> bool:
    monkeypatch.setattr(recipe_categorizer, "build_provider_query", lambda _provider: (None, "test"))
    monkeypatch.setattr(recipe_categorizer, "MealieCategorizer", lambda **kwargs: _stop(kwargs["dry_run"]))
    monkeypatch.setattr(sys, "argv", ["recipe_categorizer", *argv])
    with pytest.raises(_Seen) as seen:
        recipe_categorizer.main()
    return seen.value.dry_run


def _dredger(monkeypatch, argv: list[str]) -> bool:
    monkeypatch.setattr(dredger_main, "_configure_logging", lambda: None)
    monkeypatch.setattr(dredger_main, "run", lambda args: _stop(args.dry_run))
    monkeypatch.setattr(sys, "argv", ["recipe_dredger", *argv])
    with pytest.raises(_Seen) as seen:
        dredger_main.main()
    return seen.value.dry_run


def _tag_pipeline(monkeypatch, argv: list[str]) -> bool:
    """Runs both layers, following each child command into the real child."""
    children: list[list[str]] = []
    monkeypatch.setattr(tag_pipeline, "ai_provider_ready", lambda _provider: True)
    monkeypatch.setattr(
        tag_pipeline.subprocess, "run", lambda cmd, **_kw: children.append(cmd) or SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(sys, "argv", ["tag_pipeline", *argv])
    assert tag_pipeline.main() == 0
    rules, ai = children
    assert rules[2] == "cookdex.rule_tagger" and ai[2] == "cookdex.recipe_categorizer"
    monkeypatch.setattr(
        rule_tagger.RecipeRuleTagger, "from_taxonomy", classmethod(lambda cls, **kwargs: _stop(kwargs["dry_run"]))
    )
    monkeypatch.setattr(sys, "argv", ["rule_tagger", *rules[3:]])
    with pytest.raises(_Seen) as seen:
        rule_tagger.main()
    ai_dry_run = _categorizer(monkeypatch, ai[3:])
    assert seen.value.dry_run == ai_dry_run
    return ai_dry_run


def _rule_tagger(monkeypatch, argv: list[str]) -> bool:
    monkeypatch.setattr(
        rule_tagger.RecipeRuleTagger, "from_taxonomy", classmethod(lambda cls, **kwargs: _stop(kwargs["dry_run"]))
    )
    monkeypatch.setattr(sys, "argv", ["rule_tagger", "--from-taxonomy", *argv])
    with pytest.raises(_Seen) as seen:
        rule_tagger.main()
    return seen.value.dry_run


def _slug_repair(monkeypatch, argv: list[str]) -> bool:
    from cookdex import slug_repair

    monkeypatch.setattr(slug_repair, "safe_print", lambda message: _stop("dry_run=True" in message))
    with pytest.raises(_Seen) as seen:
        slug_repair.main(argv)
    return seen.value.dry_run


RUNNERS = {
    "cookdex.ingredient_parser": _ingredient_parser,
    "cookdex.recipe_categorizer": _categorizer,
    "cookdex.recipe_dredger": _dredger,
    "cookdex.tag_pipeline": _tag_pipeline,
    # R5: these two read only --apply and ignored DRY_RUN=true.
    "cookdex.rule_tagger": _rule_tagger,
    "cookdex.slug_repair": _slug_repair,
}
UI_JOBS = [
    ("ingredient-parse", {}, "cookdex.ingredient_parser"),
    ("tag-categorize", {"method": "ai"}, "cookdex.recipe_categorizer"),
    ("tag-categorize", {"method": "both"}, "cookdex.tag_pipeline"),
    ("recipe-dredger", {}, "cookdex.recipe_dredger"),
]


@pytest.mark.parametrize("module", sorted(RUNNERS))
def test_no_flags_and_an_empty_environment_preview(monkeypatch, module):
    assert RUNNERS[module](monkeypatch, []) is True


@pytest.mark.parametrize("module", sorted(RUNNERS))
def test_apply_writes_unless_something_asks_for_a_preview(monkeypatch, module):
    assert RUNNERS[module](monkeypatch, ["--apply"]) is False
    monkeypatch.setenv("DRY_RUN", "true")
    assert RUNNERS[module](monkeypatch, ["--apply"]) is True


@pytest.mark.parametrize("module", sorted(RUNNERS))
def test_an_explicit_dry_run_false_applies_as_in_2026_11_4(monkeypatch, module):
    monkeypatch.setenv("DRY_RUN", "false")
    assert RUNNERS[module](monkeypatch, []) is False


@pytest.mark.parametrize("module", ["cookdex.ingredient_parser", "cookdex.recipe_dredger"])
def test_dry_run_flag_is_still_accepted_and_wins(monkeypatch, module):
    assert RUNNERS[module](monkeypatch, ["--apply", "--dry-run"]) is True


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize(("task_id", "options", "module"), UI_JOBS)
def test_the_web_ui_command_applies_or_previews_as_asked(monkeypatch, task_id, options, module, dry_run):
    execution = TaskRegistry().build_execution(task_id, {**options, "dry_run": dry_run})
    assert execution.command[1:3] == ["-m", module]
    for key, value in execution.env.items():
        monkeypatch.setenv(key, value)

    assert RUNNERS[module](monkeypatch, execution.command[3:]) is dry_run


@pytest.mark.parametrize("stage", ["parse", "categorize"])
@pytest.mark.parametrize(("env", "writes"), [(None, False), ("true", False), ("false", True)])
def test_the_pipeline_parses_and_tags_for_real_only_when_told_to(monkeypatch, stage, env, writes):
    if env is not None:
        monkeypatch.setenv("DRY_RUN", env)

    command = data_maintenance.stage_command(stage, apply_cleanups=False)

    assert ("--apply" in command) is writes


def test_rule_tagger_needs_rules(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["rule_tagger"])

    with pytest.raises(SystemExit) as stopped:
        rule_tagger.main()

    assert stopped.value.code == 2
    assert "--from-taxonomy" in capsys.readouterr().err
