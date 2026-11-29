"""Jobs run as modules: --apply or DRY_RUN=false writes, anything else previews.

Until 2026.12.1 a module wrote unless DRY_RUN was true, so scripts and compose
files that set DRY_RUN=false must keep writing after the upgrade.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from cookdex import config, workflow_runner
from cookdex.webui_server.tasks import TaskRegistry
from tests.test_heal_w1_automations import _run_main


@pytest.fixture(autouse=True)
def _no_dry_run(monkeypatch):
    monkeypatch.delenv("DRY_RUN", raising=False)


@pytest.mark.parametrize("value", ["false", "False", "0", "no", "n", "off"])
def test_an_explicit_false_dry_run_applies(monkeypatch, value):
    monkeypatch.setenv("DRY_RUN", value)
    assert config.preview_only(apply=False) is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "on"])
def test_dry_run_true_and_dry_run_flags_still_win(monkeypatch, value):
    monkeypatch.setenv("DRY_RUN", value)
    assert config.preview_only(apply=True) is True
    monkeypatch.setenv("DRY_RUN", "false")
    assert config.preview_only(apply=True, forced=True) is True


def test_apply_writes_and_nothing_given_previews(monkeypatch):
    assert config.preview_only(apply=True) is False
    monkeypatch.setenv("DRY_RUN", "")
    assert config.preview_only(apply=False) is True


def test_a_default_preview_says_so_at_the_start_and_the_end():
    code = "from cookdex.config import preview_only; print('working'); preview_only(False); print('done')"
    # Empty counts as unset, and keeps a DRY_RUN from a local .env out (it only fills unset names).
    # PYTHONPATH: the package under test, not whichever copy is installed.
    env = {**os.environ, "DRY_RUN": "", "PYTHONPATH": str(Path(config.__file__).parents[1])}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()
    note = config._DEFAULT_PREVIEW_NOTE
    assert lines == ["working", note, "done", note]


def test_no_note_when_told_either_way(monkeypatch, capsys):
    monkeypatch.setattr(config, "_default_preview_announced", False)
    monkeypatch.setenv("DRY_RUN", "true")
    config.preview_only(apply=False)
    monkeypatch.setenv("DRY_RUN", "false")
    config.preview_only(apply=False)
    assert capsys.readouterr().out == ""


def test_every_web_preview_sets_dry_run_itself():
    """The web app's previews can't turn live through a DRY_RUN=false in the server's environment."""
    registry = TaskRegistry()
    for task_id in registry.task_ids:
        if "dry_run" not in {option.key for option in registry.get(task_id).options}:
            continue
        needs = {"organize-apply": {"plan": {"organize": {"changes": [{"op": "rename", "kind": "tags", "id": "t1", "name": "dinner", "to": "Dinner"}]}}}}.get(task_id, {})
        execution = registry.build_execution(task_id, {**needs, "dry_run": True})
        assert execution.env.get("DRY_RUN") == "true", task_id
        assert not execution.dangerous_requested, task_id


def test_a_step_that_sets_no_dry_run_doesnt_inherit_the_automations(monkeypatch):
    spec = {"name": "Back up", "mode": "apply", "backup_first": False,
            "steps": [{"task_id": "mealie-backup", "options": {}}, {"task_id": "slug-repair", "options": {}}]}
    calls, code = _run_main(monkeypatch, spec)
    envs = {command[2]: env for command, env in calls}
    assert "DRY_RUN" not in envs["cookdex.mealie_backup"]
    assert envs["cookdex.slug_repair"]["DRY_RUN"] == "false"
    assert code == 0
    assert workflow_runner.WORKFLOW_ENV not in envs["cookdex.slug_repair"]
