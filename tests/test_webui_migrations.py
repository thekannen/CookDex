"""state.db migrations: numbering, rollback, newer databases and upgrades that keep rows."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cookdex.webui_server import migrations
from cookdex.webui_server.migrations import MIGRATIONS, current_version, migrate
from cookdex.webui_server.state import StateStore


def test_state_db_migrations_are_numbered_and_run_once(tmp_path):
    db = tmp_path / "state.db"
    # An older database: created before numbering, with a column missing
    # and APScheduler's copy of the schedules.
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);"
        "CREATE TABLE apscheduler_jobs (id TEXT PRIMARY KEY);"
    )
    conn.close()

    applied = migrations.migrate(str(db))
    assert applied == [number for number, _, _ in migrations.MIGRATIONS]
    conn = sqlite3.connect(db)
    assert migrations.current_version(conn) == applied[-1]
    assert {"role", "last_sign_in", "force_password_reset"} <= migrations._columns(conn, "users")
    assert "warning_text" in migrations._columns(conn, "runs")
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'apscheduler_jobs'").fetchone() is None
    conn.close()
    assert migrations.migrate(str(db)) == []


def test_a_failed_migration_leaves_the_database_at_the_last_good_version(tmp_path):
    db = tmp_path / "state.db"

    def broken(conn):
        conn.execute("CREATE TABLE half_done (x INTEGER);")
        raise RuntimeError("boom")

    steps = [*migrations.MIGRATIONS, (99, "broken", broken)]
    with pytest.raises(RuntimeError):
        migrations.migrate(str(db), steps)
    conn = sqlite3.connect(db)
    assert migrations.current_version(conn) == migrations.MIGRATIONS[-1][0]
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchone() is None
    conn.close()


def test_existing_sign_ins_survive_the_hashing_migration(tmp_path):
    db = tmp_path / "state.db"
    migrations.migrate(str(db), migrations.MIGRATIONS[:2])
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO users(username, password_hash, created_at, role) VALUES('sam', 'x', 'now', 'owner')")
    conn.execute("INSERT INTO sessions VALUES('plain-token', 'sam', 'now', '2999-01-01T00:00:00Z')")
    conn.commit()
    conn.close()
    state = StateStore(db)
    state.initialize(["mealie-backup"])
    assert state.get_session("plain-token")["username"] == "sam"


def _db(tmp_path: Path) -> str:
    return str(tmp_path / "state.db")


def test_a_newer_state_db_is_left_alone(tmp_path):
    path = _db(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE future (x TEXT);")
        conn.execute("PRAGMA user_version = 99;")
    assert migrate(path) == []
    with sqlite3.connect(path) as conn:
        assert current_version(conn) == 99
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
    assert tables == {"future"}


@pytest.mark.parametrize("start", [1, 2, 3])
def test_migrating_from_an_older_version_keeps_rows(tmp_path, start):
    path = _db(tmp_path)
    assert migrate(path, MIGRATIONS[:start]) == list(range(1, start + 1))
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO users(username, password_hash, created_at) VALUES ('ann', 'h', 't');")
        conn.execute("INSERT INTO sessions VALUES ('tok', 'ann', 't', 'e');")
        conn.execute(
            "INSERT INTO runs(run_id, task_id, status, options_json, created_at, triggered_by, log_path) "
            "VALUES ('r1', 'health-check', 'succeeded', '{}', 't', 'ann', 'r1.log');"
        )
    newest = max(number for number, _, _ in MIGRATIONS)
    assert migrate(path) == list(range(start + 1, newest + 1))
    with sqlite3.connect(path) as conn:
        assert current_version(conn) == newest
        assert conn.execute("SELECT username FROM users;").fetchall() == [("ann",)]
        assert conn.execute("SELECT COUNT(*) FROM sessions;").fetchone()[0] == 1
        assert conn.execute("SELECT run_id, process_group FROM runs;").fetchall() == [("r1", None)]


def test_a_migration_another_process_applied_meanwhile_is_not_run_again(tmp_path, monkeypatch):
    path = _db(tmp_path)
    ran: list[int] = []
    steps = [(1, "one", lambda conn: ran.append(1))]
    migrate(path, steps)
    assert ran == [1]
    # This process read version 0 before the other one committed version 1.
    real = migrations.current_version
    reads: list[int] = []

    def stale_first(conn):
        reads.append(1)
        return 0 if len(reads) == 1 else real(conn)

    monkeypatch.setattr(migrations, "current_version", stale_first)
    assert migrate(path, steps) == []
    assert ran == [1]
