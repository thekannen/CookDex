"""A clean exit is a complete success only when nothing needs attention."""
from __future__ import annotations

from pathlib import Path

from cookdex.webui_server.run_grading import grade_run


def _log(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "run.log"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_clean_run_has_nothing_to_report(tmp_path):
    log = _log(tmp_path, "[start] go\n[ok] done\n[retry] Retry 1/3 failed: timeout\n[skip] left unticked\n")
    assert grade_run(log, [{"items": [{"status": "applied"}, {"status": "skipped"}]}]) == {
        "errors": 0, "error_text": "", "warning_text": "",
    }


def test_logged_errors_fail_the_run(tmp_path):
    log = _log(tmp_path, "[error] couldn't save 'soup': 500\n[error] couldn't save 'stew': 500\n")
    outcome = grade_run(log, [])
    assert outcome["errors"] == 2
    assert outcome["error_text"] == "Finished, but reported 2 errors. First: couldn't save 'soup': 500"


def test_warnings_skips_with_a_reason_and_declared_warnings_need_attention(tmp_path):
    log = _log(tmp_path, "[warn] No classification returned for beans after fallback attempts.\n")
    results = [
        {"summary": {"__title__": "AI Categorizer", "__warning__": "1 recipe couldn't be classified."}},
        {"items": [{"status": "skipped", "error": "Another recipe is already called 'Plum Jam'."}, {"status": "error", "error": "500"}]},
    ]
    outcome = grade_run(log, results)
    assert outcome["errors"] == 0
    assert outcome["warning_text"] == (
        "1 recipe couldn't be classified. 2 changes were skipped or didn't go through. "
        "1 warning in the log. First: No classification returned for beans after fallback attempts."
    )


def test_a_missing_log_is_not_an_error(tmp_path):
    assert grade_run(tmp_path / "gone.log", None)["warning_text"] == ""


def _runner(tmp_path):
    from cookdex.webui_server.runner import RunQueueManager
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize([])
    runner = RunQueueManager.__new__(RunQueueManager)
    runner.state = state
    runner.logs_dir = tmp_path
    return runner


def _finished(runner, tmp_path, run_id, log_text, status="succeeded", results=None):
    import json

    log = tmp_path / f"{run_id}.log"
    log.write_text(log_text, encoding="utf-8")
    runner.state.create_run(run_id, "tag-categorize", {}, "admin", None, str(log))
    runner.state.update_run_status(run_id, status=status, finished_at="2026-11-26T10:00:00Z", exit_code=0,
                                   error_text="boom" if status == "failed" else None)
    if results is not None:
        (tmp_path / f"{run_id}.result.jsonl").write_text("\n".join(json.dumps(r) for r in results), encoding="utf-8")
    runner.finish_results(run_id)
    return runner.state.get_run(run_id)


def test_finished_runs_are_graded_through_their_results(tmp_path):
    runner = _runner(tmp_path)
    ok = _finished(runner, tmp_path, "ok", "[ok] done\n", results=[{"summary": {"__title__": "X"}}])
    assert ok["status"] == "succeeded" and ok["warning"] is None
    warn = _finished(runner, tmp_path, "warn", "[warn] Couldn't save the scan cache.\n", results=[])
    assert warn["status"] == "succeeded"
    assert warn["warning"] == "1 warning in the log. First: Couldn't save the scan cache."
    assert not (tmp_path / "warn.result.jsonl").exists()


def test_a_run_without_a_results_file_is_still_graded(tmp_path):
    runner = _runner(tmp_path)
    run = _finished(runner, tmp_path, "err", "[error] boom\n", results=None)
    assert run["status"] == "failed" and run["error"].startswith("Finished, but reported 1 error.")
    assert run["finished_at"] == "2026-11-26T10:00:00Z" and run["warning"] is None


def test_a_failed_run_keeps_its_own_error(tmp_path):
    runner = _runner(tmp_path)
    run = _finished(runner, tmp_path, "f", "[warn] something\n", status="failed", results=[])
    assert run["status"] == "failed" and run["error"] == "boom" and run["warning"] is None


def test_long_problem_text_is_clipped(tmp_path):
    outcome = grade_run(_log(tmp_path, "[error] " + "x" * 2000 + "\n"), [])
    assert len(outcome["error_text"]) <= 300 and outcome["error_text"].endswith("...")
