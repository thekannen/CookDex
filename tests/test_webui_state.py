import json
import sqlite3
from pathlib import Path

import pytest

from cookdex.webui_server.state import StateStore


def test_state_initializes_task_policies(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize(["ingredient-parse", "cleanup-duplicates"])
    policies = store.list_task_policies()
    assert sorted(policies.keys()) == ["cleanup-duplicates", "ingredient-parse"]
    assert policies["ingredient-parse"]["allow_dangerous"] is False


def test_state_user_and_session_roundtrip(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize([])
    store.upsert_user("admin", "hash-value")
    assert store.get_password_hash("admin") == "hash-value"
    assert store.get_user("admin")["role"] == "owner"

    token = "token-1"
    expires_at = "2099-01-01T00:00:00Z"
    store.create_session(token=token, username="admin", expires_at=expires_at)
    session = store.get_session(token)
    assert session is not None
    assert session["username"] == "admin"
    assert session["expires_at"] == expires_at


def test_delete_sessions_for_user_can_preserve_current_session(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize([])
    store.upsert_user("admin", "hash-value")
    store.create_session(token="keep", username="admin", expires_at="2099-01-01T00:00:00Z")
    store.create_session(token="drop", username="admin", expires_at="2099-01-01T00:00:00Z")

    deleted = store.delete_sessions_for_user("admin", except_token="keep")

    assert deleted == 1
    assert store.get_session("keep") is not None
    assert store.get_session("drop") is None


def test_state_migrates_existing_users_to_owner_and_editor(tmp_path: Path):
    db_path = tmp_path / "state.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE users (
              username TEXT PRIMARY KEY,
              password_hash TEXT NOT NULL,
              created_at TEXT NOT NULL,
              force_password_reset INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            "INSERT INTO users(username, password_hash, created_at, force_password_reset) VALUES(?, ?, ?, ?);",
            ("admin", "hash-1", "2026-01-01T00:00:00Z", 0),
        )
        conn.execute(
            "INSERT INTO users(username, password_hash, created_at, force_password_reset) VALUES(?, ?, ?, ?);",
            ("editor", "hash-2", "2026-01-02T00:00:00Z", 0),
        )
        conn.commit()
    finally:
        conn.close()

    store = StateStore(db_path)
    store.initialize([])

    users = {item["username"]: item for item in store.list_users()}
    assert users["admin"]["role"] == "owner"
    assert users["editor"]["role"] == "editor"


def test_update_user_role_guarded_blocks_demoting_last_owner(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize([])
    store.upsert_user("admin", "hash-admin")

    with pytest.raises(ValueError, match="At least one owner account must remain."):
        store.update_user_role_guarded("admin", "editor")

    assert store.get_user("admin")["role"] == "owner"


def test_delete_user_guarded_blocks_removing_last_owner(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize([])
    store.upsert_user("admin", "hash-admin")
    store.create_user("editor", "hash-editor", role="editor")

    with pytest.raises(ValueError, match="At least one owner account must remain."):
        store.delete_user_guarded("admin")

    assert store.get_user("admin")["role"] == "owner"
    assert store.get_user("editor")["role"] == "editor"


def test_guarded_owner_mutations_allow_safe_changes(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize([])
    store.upsert_user("admin", "hash-admin")
    store.create_user("editor", "hash-editor", role="editor")

    promoted = store.update_user_role_guarded("editor", "owner")
    assert promoted is not None
    assert promoted["role"] == "owner"

    deleted = store.delete_user_guarded("admin")
    assert deleted is True
    assert store.get_user("admin") is None
    assert store.get_user("editor")["role"] == "owner"


def test_prune_runs_keeps_newest_and_drops_the_rest_with_their_run_log_rows(tmp_path, monkeypatch):
    from cookdex.webui_server import state as state_mod
    from cookdex.webui_server.state import StateStore

    # Every run gets the same created_at. Wall-clock resolution is coarse on
    # some platforms (this failed only on Windows CI), so runs created in
    # quick succession really can share a timestamp -- pinning it reproduces
    # that everywhere and keeps the ordering guarantee under test.
    monkeypatch.setattr(state_mod, "utc_now_iso", lambda: "2026-07-25T12:00:00Z")

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])

    for i in range(10):
        state.create_run(
            run_id=f"run-{i:02d}",
            task_id="mealie-backup",
            options={},
            triggered_by="test",
            schedule_id=None,
            log_path=f"/tmp/run-{i:02d}.log",
        )
        state.update_run_log_size(f"run-{i:02d}", 128)

    assert state.prune_runs(keep=3) == 7

    remaining = [row["run_id"] for row in state.list_runs(limit=100)]
    assert sorted(remaining) == ["run-07", "run-08", "run-09"]

    # run_logs rows for pruned runs go too.
    assert state.get_run("run-00") is None
    with state._connect(readonly=True) as conn:
        log_ids = [row[0] for row in conn.execute("SELECT run_id FROM run_logs;").fetchall()]
    assert sorted(log_ids) == ["run-07", "run-08", "run-09"]


def test_prune_runs_no_op_when_under_limit(tmp_path):
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])
    state.create_run(
        run_id="only",
        task_id="mealie-backup",
        options={},
        triggered_by="test",
        schedule_id=None,
        log_path="/tmp/only.log",
    )
    assert state.prune_runs(keep=10) == 0
    assert state.get_run("only") is not None


def test_connection_is_reused_within_a_thread(tmp_path):
    """Connecting per operation dominated request time; the connection is pooled per thread."""
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])

    first = state._thread_connection()
    for _ in range(10):
        state.count_runs()
    assert state._thread_connection() is first

    state.close()
    assert state._thread_connection() is not first


def test_nested_connect_defers_commit_to_outermost(tmp_path):
    """A nested block must not commit work its caller has not finished."""
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["mealie-backup"])

    class Boom(Exception):
        pass

    try:
        with state._connect() as conn:
            conn.execute(
                "INSERT INTO app_settings(key, value_json, updated_at) VALUES('OUTER','1','now');"
            )
            with state._connect(readonly=True) as inner:
                inner.execute("SELECT 1;").fetchone()
            raise Boom()
    except Boom:
        pass

    # The inner readonly block must not have committed the outer's insert.
    assert "OUTER" not in state.list_settings()


def test_retire_managed_taxonomy_exports_then_drops_it(tmp_path):
    import sqlite3

    from cookdex.webui_server.state import StateStore

    db = tmp_path / "state.db"
    state = StateStore(db)
    state.initialize(["mealie-backup"])
    with sqlite3.connect(db) as conn:  # the table an older CookDex left behind
        conn.execute("CREATE TABLE taxonomy (id INTEGER PRIMARY KEY, collection TEXT, name TEXT, data_json TEXT, position INTEGER, updated_at TEXT);")
        conn.execute("INSERT INTO taxonomy VALUES (1, 'labels', 'Produce', '{\"color\": \"#43a047\"}', 0, 'x');")
        conn.execute("INSERT INTO taxonomy VALUES (2, 'tags', 'Quick', '{}', 0, 'x');")
    state.set_document("taxonomy_workspace_draft", {"tags": [{"name": "Draft Tag"}]})

    path = state.retire_managed_taxonomy(tmp_path / "reports")

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["labels"] == [{"name": "Produce", "color": "#43a047"}]
    assert document["tags"] == [{"name": "Quick"}]
    assert document["unpublished_draft"] == {"tags": [{"name": "Draft Tag"}]}
    assert state.get_document("taxonomy_workspace_draft") is None
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'taxonomy';").fetchone() is None
    assert state.retire_managed_taxonomy(tmp_path / "reports") is None  # only once


def test_retire_schedules_turns_them_off_with_a_reason(tmp_path):
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize(["health-check"])
    record = state.create_schedule(
        schedule_id="s1", name="Nightly refresh", task_id="taxonomy-refresh", schedule_kind="interval",
        schedule_data={"seconds": 3600}, options={}, enabled=True,
    )
    assert state.retire_schedules({"taxonomy-refresh": "Retired. Use Organize."}) == 1
    updated = state.get_schedule(record["schedule_id"])
    assert updated["enabled"] is False or updated["enabled"] == 0
    assert updated["validation_error"] == "Retired. Use Organize."
    assert state.retire_schedules({"taxonomy-refresh": "Retired. Use Organize."}) == 0


def test_recover_interrupted_runs_closes_out_orphans(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize(["clean-recipes"])
    for run_id in ("queued-1", "running-1", "done-1"):
        store.create_run(run_id, "clean-recipes", {}, "admin", None, str(tmp_path / f"{run_id}.log"))
    store.update_run_status("running-1", status="running")
    store.update_run_status("done-1", status="succeeded")

    assert store.recover_interrupted_runs() == 2

    statuses = {run["run_id"]: run["status"] for run in store.list_runs(limit=10)}
    assert statuses == {"queued-1": "canceled", "running-1": "failed", "done-1": "succeeded"}
    assert store.recover_interrupted_runs() == 0


def test_run_results_are_pruned_with_their_runs(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize(["clean-recipes"])
    for run_id in ("old", "new"):
        store.create_run(run_id, "clean-recipes", {}, "admin", None, str(tmp_path / f"{run_id}.log"))
        store.set_run_results(run_id, [{"source": "x", "summary": {"n": run_id}}])
    assert store.get_run_results("new") == [{"source": "x", "summary": {"n": "new"}}]

    store.prune_runs(keep=1)
    remaining = {run["run_id"] for run in store.list_runs(limit=10)}
    assert len(remaining) == 1
    gone = ({"old", "new"} - remaining).pop()
    assert store.get_run_results(gone) is None
