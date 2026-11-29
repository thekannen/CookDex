"""An automation stops at a failed step unless told to carry on (workflow_runner)."""
from __future__ import annotations

import json

import pytest

from cookdex import workflow_runner


def _run(monkeypatch, capsys, **spec_extra) -> tuple[int, list[list[str]], str]:
    spec = {"name": "Checks", "mode": "preview", "steps": [
        {"task_id": "health-check", "options": {}},
        {"task_id": "health-check", "options": {}},
    ], **spec_extra}
    monkeypatch.setenv(workflow_runner.WORKFLOW_ENV, json.dumps(spec))
    ran: list[list[str]] = []
    codes = iter([1, 0, 0, 0])

    def fake_run(command, _env):
        ran.append(command)
        return next(codes)

    monkeypatch.setattr(workflow_runner, "_run", fake_run)
    code = workflow_runner.main()
    return code, ran, capsys.readouterr().out


def test_a_failed_step_stops_the_run_by_default(monkeypatch, capsys):
    code, ran, out = _run(monkeypatch, capsys)
    assert code == 1
    assert len(ran) == 1
    assert "Stopped here; 1 later step(s) didn't run." in out


@pytest.mark.parametrize("stop_on_error", [False])
def test_with_stop_on_error_off_the_next_step_still_runs(monkeypatch, capsys, stop_on_error):
    code, ran, out = _run(monkeypatch, capsys, stop_on_error=stop_on_error)
    assert code == 1  # the run still reports the failed step
    assert len(ran) == 2
    assert "Stopped here" not in out
