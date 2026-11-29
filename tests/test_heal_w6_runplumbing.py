"""Run plumbing: timeouts, failed backups, log rotation, crash recovery."""
from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path
from unittest.mock import Mock


from cookdex.webui_server import state as state_module
from cookdex.webui_server.runner import RunQueueManager
from cookdex.webui_server.state import StateStore
from cookdex.webui_server.tasks import TaskExecution


def _manager(tmp_path: Path, execution: TaskExecution, *, max_log_files: int = 50):
    state = Mock()
    state.get_run.return_value = {"status": "running"}
    registry = Mock()
    registry.build_execution.return_value = execution
    manager = RunQueueManager(state=state, registry=registry, environment_provider=lambda: {},
                              logs_dir=tmp_path, max_log_files=max_log_files)
    return manager, state


def _final_status(state: Mock) -> dict:
    return [c.kwargs for c in state.update_run_status.call_args_list][-1]


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    return False


# ── T19: max duration, failed backup ──


def test_a_run_past_its_max_duration_is_ended(tmp_path):
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    manager, state = _manager(tmp_path, TaskExecution(command=sleeper, env={}, dangerous_requested=False, max_duration=1))
    started = time.monotonic()
    manager._execute_run("run-t", {"run_id": "run-t", "task_id": "x", "options": {}, "log_path": str(tmp_path / "t.log")})
    assert time.monotonic() - started < 20
    final = _final_status(state)
    assert final["status"] == "failed" and final["error_text"].startswith("Timed out")
    pid = next(c.args[1] for c in state.set_run_process_group.call_args_list if c.args[1])
    assert _gone(pid)
    assert state.set_run_process_group.call_args_list[-1].args == ("run-t", None)


def test_a_failed_backup_means_the_job_never_starts(tmp_path):
    marker = tmp_path / "job-ran"
    execution = TaskExecution(
        command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
        env={}, dangerous_requested=False,
        pre_commands=[[sys.executable, "-c", "import sys; sys.exit(3)"]],
    )
    manager, state = _manager(tmp_path, execution)
    manager._execute_run("run-b", {"run_id": "run-b", "task_id": "x", "options": {}, "log_path": str(tmp_path / "b.log")})
    final = _final_status(state)
    assert final["status"] == "failed" and final["exit_code"] == 3
    assert "Pre-command failed" in final["error_text"]
    assert not marker.exists()


# ── B18: log rotation ──


def test_fewer_logs_than_the_limit_are_all_kept(tmp_path):
    manager, _ = _manager(tmp_path, Mock(), max_log_files=4)
    for n in range(3):
        (tmp_path / f"run-{n}.log").write_text("x")
    manager._rotate_logs()
    assert len(list(tmp_path.glob("*.log"))) == 3


def test_only_the_oldest_logs_past_the_limit_go(tmp_path):
    manager, _ = _manager(tmp_path, Mock(), max_log_files=2)
    for n in range(3):
        path = tmp_path / f"run-{n}.log"
        path.write_text("x")
        os.utime(path, (n + 1, n + 1))
    manager._rotate_logs()
    assert sorted(p.name for p in tmp_path.glob("*.log")) == ["run-1.log", "run-2.log"]


# ── D16: a job a crashed server left running ──


def _running(store: StateStore, tmp_path: Path, run_id: str, pgid: int) -> None:
    store.create_run(run_id, "clean-recipes", {}, "admin", None, str(tmp_path / f"{run_id}.log"))
    store.update_run_status(run_id, status="running")
    store.set_run_process_group(run_id, pgid)


PGID = 424242


def _fake_proc(root: Path, *, run_id: str | None = "run-o", parent: int = 1) -> Path:
    """A /proc with one process leading group PGID."""
    folder = root / "proc" / str(PGID)
    folder.mkdir(parents=True)
    env = [b"PATH=/usr/bin"] + ([f"COOKDEX_RUN_ID={run_id}".encode()] if run_id else [])
    (folder / "environ").write_bytes(b"\0".join(env) + b"\0")
    (folder / "stat").write_text(f"{PGID} (python3 (job)) S {parent} {PGID} {PGID} 0")
    return root / "proc"


def _recover(tmp_path: Path, monkeypatch, proc: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize(["clean-recipes"])
    _running(store, tmp_path, "run-o", PGID)
    monkeypatch.setattr(state_module, "_PROC", proc)
    killpg = Mock(side_effect=[None, ProcessLookupError()])  # SIGTERM, then it's gone
    monkeypatch.setattr(state_module.os, "killpg", killpg, raising=False)
    assert store.recover_interrupted_runs() == 1
    assert store.get_run("run-o")["status"] == "failed"
    return killpg


def test_recovery_ends_a_verified_orphan(tmp_path, monkeypatch):
    killpg = _recover(tmp_path, monkeypatch, _fake_proc(tmp_path))
    assert killpg.call_args_list[0].args == (PGID, signal.SIGTERM)


def test_a_reused_process_id_is_left_alone(tmp_path, monkeypatch):
    killpg = _recover(tmp_path, monkeypatch, _fake_proc(tmp_path, run_id="another-run"))
    killpg.assert_not_called()


def test_a_job_whose_server_is_still_alive_is_left_alone(tmp_path, monkeypatch, caplog):
    killpg = _recover(tmp_path, monkeypatch, _fake_proc(tmp_path, parent=5150))
    killpg.assert_not_called()
    assert "still running" in caplog.text and "run-o" in caplog.text


def test_where_the_job_cant_be_checked_it_is_left_alone_with_a_warning(tmp_path, monkeypatch, caplog):
    killpg = _recover(tmp_path, monkeypatch, tmp_path / "no-proc-here")
    killpg.assert_not_called()
    assert "run-o" in caplog.text and "left alone" in caplog.text


def test_recovery_never_signals_its_own_process_group(tmp_path, monkeypatch):
    store = StateStore(tmp_path / "state.db")
    store.initialize(["clean-recipes"])
    _running(store, tmp_path, "run-self", os.getpid())
    killpg = Mock()
    monkeypatch.setattr(state_module.os, "killpg", killpg, raising=False)
    assert store.recover_interrupted_runs() == 1
    killpg.assert_not_called()
