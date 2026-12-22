from __future__ import annotations

import io
import os
import signal
from pathlib import Path
from unittest.mock import Mock, patch

from cookdex.webui_server import lanes
from cookdex.webui_server.runner import (
    RunQueueManager,
    _resolve_max_duration_seconds,
    _Slot,
)
from cookdex.webui_server.tasks import TaskExecution


def _build_manager(*, logs_dir: Path) -> tuple[RunQueueManager, Mock, Mock]:
    state = Mock()
    registry = Mock()
    manager = RunQueueManager(
        state=state,
        registry=registry,
        environment_provider=lambda: {},
        logs_dir=logs_dir,
        max_log_files=50,
    )
    return manager, state, registry


def test_resolve_max_duration_uses_runtime_setting() -> None:
    assert _resolve_max_duration_seconds({"MAX_RUN_DURATION_SECONDS": "21600"}, None) == 21600


def test_resolve_max_duration_caps_runtime_setting_at_12_hours() -> None:
    assert _resolve_max_duration_seconds({"MAX_RUN_DURATION_SECONDS": "999999"}, None) == 43200


def test_resolve_max_duration_caps_task_override_at_12_hours() -> None:
    assert _resolve_max_duration_seconds({"MAX_RUN_DURATION_SECONDS": "21600"}, 999999) == 43200


def test_resolve_max_duration_uses_default_for_invalid_runtime_setting() -> None:
    assert _resolve_max_duration_seconds({"MAX_RUN_DURATION_SECONDS": "not-a-number"}, None) == 14400


def test_cancel_running_run_terminates_process_group(tmp_path: Path) -> None:
    manager, state, _registry = _build_manager(logs_dir=tmp_path)

    state.get_run.return_value = {"run_id": "run-1", "status": "running"}
    proc = Mock()
    proc.pid = 4321
    proc.poll.return_value = None
    manager._active["run-1"] = proc

    with patch("os.getpgid", return_value=4321, create=True), patch("os.killpg", create=True) as killpg:
        canceled = manager.cancel("run-1")

    assert canceled is True
    killpg.assert_called_once_with(4321, signal.SIGTERM)
    state.update_run_status.assert_called_once()
    kwargs = state.update_run_status.call_args.kwargs
    assert kwargs["status"] == "canceled"
    assert kwargs["error_text"] == "Stopped while running. Changes it made before then stay."


def test_cancel_without_process_groups_terminates_the_process(tmp_path: Path, monkeypatch) -> None:
    # Windows has no os.killpg, so cancel must signal the process itself.
    monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.delattr(os, "getpgid", raising=False)
    manager, state, _registry = _build_manager(logs_dir=tmp_path)
    state.get_run.return_value = {"run_id": "run-1", "status": "running"}
    proc = Mock()
    proc.poll.return_value = None
    manager._active["run-1"] = proc

    assert manager.cancel("run-1") is True

    proc.terminate.assert_called_once_with()
    proc.kill.assert_not_called()
    assert state.update_run_status.call_args.kwargs["status"] == "canceled"


def test_run_one_marks_failed_when_execute_raises(tmp_path: Path) -> None:
    manager, state, _registry = _build_manager(logs_dir=tmp_path)
    run_id = "run-2"
    log_path = tmp_path / f"{run_id}.log"
    run_record = {"run_id": run_id, "task_id": "data-maintenance", "status": "queued", "log_path": str(log_path)}
    running_record = dict(run_record)
    running_record["status"] = "running"

    calls = {"count": 0}

    def _get_run(_run_id: str):
        calls["count"] += 1
        if calls["count"] == 1:
            return run_record
        return running_record

    state.get_run.side_effect = _get_run
    manager._execute_run = Mock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]

    manager._run_one(_Slot(run_id, "data-maintenance", lanes.HEAVY, frozenset({lanes.EVERYTHING}), "Data Maintenance"))

    assert state.update_run_status.call_count >= 1
    assert any(
        c.args and c.args[0] == run_id
        and c.kwargs.get("status") == "failed"
        and "Runner internal error" in str(c.kwargs.get("error_text"))
        for c in state.update_run_status.call_args_list
    )
    assert log_path.exists()


def test_execute_run_starts_subprocess_in_new_session(tmp_path: Path) -> None:
    manager, state, registry = _build_manager(logs_dir=tmp_path)
    run_id = "run-3"
    run_record = {"run_id": run_id, "task_id": "ingredient-parse", "options": {}, "log_path": str(tmp_path / "r3.log")}

    registry.build_execution.return_value = TaskExecution(
        command=["python", "-m", "cookdex.ingredient_parser", "--max", "1"],
        env={},
        dangerous_requested=False,
    )
    state.get_run.return_value = {"status": "running"}
    state.get_run_results.return_value = []

    proc = Mock()
    proc.stdout = io.StringIO("line-1\nline-2\n")
    proc.wait.return_value = 0

    with patch("subprocess.Popen", return_value=proc) as popen:
        manager._execute_run(run_id, run_record)

    assert popen.call_count == 1
    assert popen.call_args.kwargs.get("start_new_session") is True
    status_calls = [c.kwargs.get("status") for c in state.update_run_status.call_args_list]
    assert "running" in status_calls
    assert "succeeded" in status_calls
    state.update_run_log_size.assert_called()


def test_run_results_are_recorded_from_parent_and_child_processes(tmp_path: Path) -> None:
    import sys

    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["clean-recipes"])
    registry = Mock()
    manager = RunQueueManager(
        state=state,
        registry=registry,
        environment_provider=lambda: {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        logs_dir=tmp_path / "logs",
        max_log_files=50,
    )
    child = "from cookdex.reporting import emit_summary; emit_summary({'__title__': 'Stage', 'Deleted': 2})"
    parent = (
        "import subprocess, sys; "
        f"subprocess.run([sys.executable, '-c', {child!r}], check=True); "
        "from cookdex.reporting import emit_summary; emit_summary({'__title__': 'Pipeline', 'Stages Run': 1})"
    )
    registry.build_execution.return_value = TaskExecution(
        command=[sys.executable, "-c", parent], env={}, dangerous_requested=False
    )
    run_id = "run-results"
    log_path = tmp_path / "logs" / f"{run_id}.log"
    state.create_run(run_id, "clean-recipes", {}, "admin", None, str(log_path))

    manager._execute_run(run_id, state.get_run(run_id))
    results = manager.ingest_results(run_id)

    assert state.get_run(run_id)["status"] == "succeeded"
    assert [entry["summary"] for entry in results] == [
        {"__title__": "Stage", "Deleted": 2},
        {"__title__": "Pipeline", "Stages Run": 1},
    ]
    # The log still carries the [summary] lines the current UI reads.
    assert "[summary]" in log_path.read_text(encoding="utf-8")
    # The result file is consumed; stored results remain and outlive the log.
    assert not (tmp_path / "logs" / f"{run_id}.result.jsonl").exists()
    log_path.unlink()
    assert manager.ingest_results(run_id) == results
