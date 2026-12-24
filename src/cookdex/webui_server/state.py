from __future__ import annotations

import json
import logging
import os
import signal
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock, local
from typing import Any, Iterator

from ..deleted_recipes import RUN_ID_ENV
from .migrations import hash_token

logger = logging.getLogger(__name__)



# Where Linux shows each process's environment and parent; tests point it elsewhere.
_PROC = Path("/proc")


def _orphaned_job(pgid: int, run_id: str) -> str:
    """Whether the process leading *pgid* is that run's job, left behind by a
    server that's gone: "yes", or why it's left alone ("" when there's nothing
    to say, like a process that's already gone)."""
    if pgid <= 1 or pgid == os.getpid() or (hasattr(os, "getpgrp") and pgid == os.getpgrp()):
        return ""
    if not _PROC.is_dir():
        return "this system can't show whether it's still that run's job"
    try:
        environ = (_PROC / str(pgid) / "environ").read_bytes()
        stat = (_PROC / str(pgid) / "stat").read_text()
    except OSError:
        return ""  # gone
    if f"{RUN_ID_ENV}={run_id}".encode() not in environ.split(b"\0"):
        return ""  # the id now belongs to another process
    # A job whose server died is handed to init (pid 1). One with another
    # parent still has its server: another CookDex using this state.db.
    parent = stat.rpartition(")")[2].split()[1:2]
    if parent != ["1"]:
        return "its CookDex server is still running"
    return "yes"


def end_process_group(pgid: int, run_id: str, *, grace_seconds: float = 2.0) -> bool:
    """End a job left running by a server that crashed. True when one was ended.

    Only a job whose identity can be checked (Linux) is ended; anywhere else,
    or while its server is still alive, it's left alone with a warning.
    """
    verdict = _orphaned_job(pgid, run_id)
    if verdict != "yes":
        if verdict:
            logger.warning("Run %s may still be running as process %s, left alone: %s", run_id, pgid, verdict)
        return False
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return False  # already gone, or not ours to signal
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except OSError:
            return True
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
    return True


def _may_be_running(pgid: int, run_id: str) -> bool:
    """Whether a run's job may still be going, though its server isn't tracking it."""
    if not _orphaned_job(pgid, run_id):
        return False
    if _PROC.is_dir() or not hasattr(os, "killpg"):
        return _PROC.is_dir()
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # there, but not ours to signal
        pass
    return True


VALID_USER_ROLES = frozenset({"owner", "editor"})

# Kept a little above the runner's default log-file retention so a run row
# outlives its log rather than the reverse.
DEFAULT_RUN_HISTORY_LIMIT = 500


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_user_role(role: str | None) -> str:
    value = str(role or "").strip().lower() or "editor"
    if value not in VALID_USER_ROLES:
        raise ValueError(f"Unsupported user role: {role}")
    return value


class StateStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._write_lock = RLock()  # taken again by writes inside transaction()
        self._local = local()

    def _thread_connection(self) -> sqlite3.Connection:
        """Return this thread's connection, opening it on first use.

        Connecting and re-applying the PRAGMAs costs far more than the
        queries themselves, and a single page load performs dozens of
        operations, so the connection is kept for the life of the thread.
        """
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        self._local.conn = conn
        return conn

    def close(self) -> None:
        """Close this thread's connection, if it has one."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            self._local.conn = None
            conn.close()

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._thread_connection()
        # The connection is shared across calls on this thread, so only the
        # outermost block may commit or roll back — otherwise a nested call
        # would finalize work its caller had not finished.
        depth = getattr(self._local, "depth", 0)
        pending_write = getattr(self._local, "pending_write", False) or not readonly
        self._local.depth = depth + 1
        self._local.pending_write = pending_write
        try:
            yield conn
            if depth == 0 and pending_write:
                conn.commit()
        except BaseException:
            if depth == 0:
                conn.rollback()
            raise
        finally:
            self._local.depth = depth
            if depth == 0:
                self._local.pending_write = False

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Save every write made inside together, or none of them."""
        with self._write_lock, self._connect():
            yield

    def initialize(self, task_ids: list[str]) -> None:
        from .migrations import migrate

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            # Schema changes are numbered migrations (see migrations.py).
            migrate(str(self.db_path))
            with self._connect() as conn:
                self._backfill_user_roles(conn)
                now = utc_now_iso()
                for task_id in task_ids:
                    conn.execute(
                        """
                        INSERT INTO task_policies(task_id, allow_dangerous, updated_at)
                        VALUES(?, 0, ?)
                        ON CONFLICT(task_id) DO NOTHING;
                        """,
                        (task_id, now),
                    )
                # Update query planner statistics for better index selection.
                conn.execute("ANALYZE;")

    @staticmethod
    def _backfill_user_roles(conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            "SELECT username, role FROM users ORDER BY created_at ASC, username ASC;"
        ).fetchall()
        if not rows:
            return

        owner_found = False
        for row in rows:
            username = str(row["username"])
            raw_role = row["role"]
            try:
                role = normalize_user_role(str(raw_role)) if raw_role is not None else "editor"
            except ValueError:
                role = "editor"
            if role == "owner":
                owner_found = True
            if raw_role != role:
                conn.execute("UPDATE users SET role = ? WHERE username = ?;", (role, username))

        if not owner_found:
            conn.execute("UPDATE users SET role = 'owner' WHERE username = ?;", (str(rows[0]["username"]),))

    def has_users(self) -> bool:
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT 1 FROM users LIMIT 1;").fetchone()
            return row is not None

    def count_users(self) -> int:
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS value FROM users;").fetchone()
            return int(row["value"]) if row is not None else 0

    def list_users(self) -> list[dict]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT u.username, u.created_at, u.force_password_reset, u.role,
                       COALESCE(u.last_sign_in, (SELECT MAX(s.created_at) FROM sessions s WHERE s.username = u.username)) AS last_sign_in
                FROM users u ORDER BY u.username ASC;
                """
            ).fetchall()
        return [
            {
                "username": str(row["username"]),
                "created_at": str(row["created_at"]),
                "force_password_reset": bool(row["force_password_reset"]),
                "role": normalize_user_role(str(row["role"])),
                # Older installs only know sign-ins from sessions still open.
                "last_sign_in": str(row["last_sign_in"]) if row["last_sign_in"] else None,
            }
            for row in rows
        ]

    def get_user(self, username: str) -> dict[str, Any] | None:
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT username, created_at, force_password_reset, role FROM users WHERE username = ?;",
                (username,),
            ).fetchone()
        if row is None:
            return None
        return {
            "username": str(row["username"]),
            "created_at": str(row["created_at"]),
            "force_password_reset": bool(row["force_password_reset"]),
            "role": normalize_user_role(str(row["role"])),
        }

    def create_user(
        self,
        username: str,
        password_hash: str,
        force_reset: bool = False,
        role: str = "editor",
    ) -> bool:
        normalized_role = normalize_user_role(role)
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                row = conn.execute("SELECT 1 FROM users WHERE username = ? LIMIT 1;", (username,)).fetchone()
                if row is not None:
                    return False
                conn.execute(
                    "INSERT INTO users(username, password_hash, created_at, force_password_reset, role) VALUES(?, ?, ?, ?, ?);",
                    (username, password_hash, now, 1 if force_reset else 0, normalized_role),
                )
        return True

    def create_first_owner(self, username: str, password_hash: str) -> bool:
        """Create the owner account, but only while no account exists.

        The check and the insert share one lock and transaction, so two
        setup requests racing each other can't both create an owner.
        """
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                if conn.execute("SELECT 1 FROM users LIMIT 1;").fetchone() is not None:
                    return False
                conn.execute(
                    "INSERT INTO users(username, password_hash, created_at, force_password_reset, role)"
                    " VALUES(?, ?, ?, 0, 'owner');",
                    (username, password_hash, now),
                )
        return True

    def upsert_user(self, username: str, password_hash: str, role: str | None = None) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                existing = conn.execute("SELECT role FROM users WHERE username = ?;", (username,)).fetchone()
                if existing is not None and existing["role"] is not None:
                    normalized_role = normalize_user_role(str(existing["role"]))
                elif role is not None:
                    normalized_role = normalize_user_role(role)
                else:
                    has_users = conn.execute("SELECT 1 FROM users LIMIT 1;").fetchone() is not None
                    normalized_role = "editor" if has_users else "owner"
                conn.execute(
                    """
                    INSERT INTO users(username, password_hash, created_at, role)
                    VALUES(?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                      password_hash=excluded.password_hash;
                    """,
                    (username, password_hash, now, normalized_role),
                )

    def update_password(self, username: str, password_hash: str) -> bool:
        with self._write_lock:
            with self._connect() as conn:
                result = conn.execute(
                    "UPDATE users SET password_hash = ?, force_password_reset = 0 WHERE username = ?;",
                    (password_hash, username),
                )
                return int(result.rowcount or 0) > 0

    def set_force_password_reset(self, username: str, value: bool) -> bool:
        with self._write_lock:
            with self._connect() as conn:
                result = conn.execute(
                    "UPDATE users SET force_password_reset = ? WHERE username = ?;",
                    (1 if value else 0, username),
                )
                return int(result.rowcount or 0) > 0

    def get_force_password_reset(self, username: str) -> bool:
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT force_password_reset FROM users WHERE username = ?;", (username,)
            ).fetchone()
            if row is None:
                return False
            return bool(row["force_password_reset"])

    def get_password_hash(self, username: str) -> str | None:
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE username = ?;", (username,)).fetchone()
            if row is None:
                return None
            return str(row["password_hash"])

    def update_user_role_guarded(self, username: str, role: str) -> dict[str, Any] | None:
        normalized_role = normalize_user_role(role)
        with self._write_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT role FROM users WHERE username = ?;",
                    (username,),
                ).fetchone()
                if row is None:
                    return None
                current_role = normalize_user_role(str(row["role"]))
                if current_role == "owner" and normalized_role != "owner":
                    owner_count_row = conn.execute(
                        "SELECT COUNT(*) AS value FROM users WHERE role = 'owner';"
                    ).fetchone()
                    owner_count = int(owner_count_row["value"]) if owner_count_row is not None else 0
                    if owner_count <= 1:
                        raise ValueError("At least one owner account must remain.")
                conn.execute(
                    "UPDATE users SET role = ? WHERE username = ?;",
                    (normalized_role, username),
                )
        return self.get_user(username)

    def delete_user_guarded(self, username: str) -> bool | None:
        with self._write_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT role FROM users WHERE username = ?;",
                    (username,),
                ).fetchone()
                if row is None:
                    return None
                current_role = normalize_user_role(str(row["role"]))
                if current_role == "owner":
                    owner_count_row = conn.execute(
                        "SELECT COUNT(*) AS value FROM users WHERE role = 'owner';"
                    ).fetchone()
                    owner_count = int(owner_count_row["value"]) if owner_count_row is not None else 0
                    if owner_count <= 1:
                        raise ValueError("At least one owner account must remain.")
                total_row = conn.execute("SELECT COUNT(*) AS value FROM users;").fetchone()
                total_count = int(total_row["value"]) if total_row is not None else 0
                if total_count <= 1:
                    raise ValueError("At least one account must remain.")
                conn.execute("DELETE FROM sessions WHERE username = ?;", (username,))
                result = conn.execute("DELETE FROM users WHERE username = ?;", (username,))
                return int(result.rowcount or 0) > 0

    def create_session(self, token: str, username: str, expires_at: str) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO sessions(token, username, created_at, expires_at)
                    VALUES(?, ?, ?, ?);
                    """,
                    # Only a hash of the token is stored, so a copy of state.db
                    # can't be used to sign in as anyone.
                    (hash_token(token), username, now, expires_at),
                )
                conn.execute("UPDATE users SET last_sign_in = ? WHERE username = ?;", (now, username))

    def get_session(self, token: str) -> dict[str, Any] | None:
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT token, username, created_at, expires_at FROM sessions WHERE token = ?;",
                (hash_token(token),),
            ).fetchone()
            if row is None:
                return None
            return dict(row)

    def delete_session(self, token: str) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token = ?;", (hash_token(token),))

    def delete_sessions_for_user(self, username: str, except_token: str | None = None) -> int:
        with self._write_lock:
            with self._connect() as conn:
                if except_token:
                    result = conn.execute(
                        "DELETE FROM sessions WHERE username = ? AND token != ?;",
                        (username, hash_token(except_token)),
                    )
                else:
                    result = conn.execute("DELETE FROM sessions WHERE username = ?;", (username,))
                return int(result.rowcount or 0)

    def purge_expired_sessions(self, now_iso: str) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM sessions WHERE expires_at <= ?;", (now_iso,))

    def prune_runs(self, keep: int = DEFAULT_RUN_HISTORY_LIMIT) -> int:
        """Drop all but the newest *keep* runs. Returns rows deleted.

        Log files are rotated by the runner, but without this the runs table
        grows without bound and carries rows whose log file is long gone.

        Ordering breaks ties on rowid: ``created_at`` comes from a wall clock
        whose resolution is coarse on some platforms, so runs created in
        quick succession can share a timestamp. Without the tiebreaker the
        newest-N selection is arbitrary among them and pruning can drop a
        newer run while keeping an older one.
        """
        if keep <= 0:
            return 0
        with self._write_lock:
            with self._connect() as conn:
                result = conn.execute(
                    """
                    DELETE FROM runs
                    WHERE run_id NOT IN (
                      SELECT run_id FROM runs
                      ORDER BY created_at DESC, rowid DESC
                      LIMIT ?
                    );
                    """,
                    (keep,),
                )
                deleted = int(result.rowcount or 0)
                if deleted:
                    conn.execute(
                        "DELETE FROM run_logs WHERE run_id NOT IN (SELECT run_id FROM runs);"
                    )
                    conn.execute(
                        "DELETE FROM run_results WHERE run_id NOT IN (SELECT run_id FROM runs);"
                    )
                return deleted

    def create_run(
        self,
        run_id: str,
        task_id: str,
        options: dict[str, Any],
        triggered_by: str,
        schedule_id: str | None,
        log_path: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        payload = json.dumps(options, sort_keys=True)
        with self._write_lock:
            with self._connect() as conn:
                # Both inserts are in a single transaction (atomic).
                conn.execute(
                    """
                    INSERT INTO runs(
                      run_id, task_id, status, options_json, created_at, started_at,
                      finished_at, exit_code, error_text, triggered_by, schedule_id, log_path
                    ) VALUES (?, ?, 'queued', ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?);
                    """,
                    (run_id, task_id, payload, now, triggered_by, schedule_id, log_path),
                )
                conn.execute(
                    """
                    INSERT INTO run_logs(run_id, log_path, size_bytes, updated_at)
                    VALUES(?, ?, 0, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                      log_path=excluded.log_path,
                      updated_at=excluded.updated_at;
                    """,
                    (run_id, log_path, now),
                )
        return self.get_run(run_id) or {}

    def count_runs(self) -> int:
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS value FROM runs;").fetchone()
            return int(row["value"]) if row is not None else 0

    def count_schedules(self) -> int:
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS value FROM schedules;").fetchone()
            return int(row["value"]) if row is not None else 0

    def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT run_id, task_id, status, options_json, created_at, started_at, finished_at,
                       exit_code, error_text, warning_text, triggered_by, schedule_id, log_path
                FROM runs
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT run_id, task_id, status, options_json, created_at, started_at, finished_at,
                       exit_code, error_text, warning_text, triggered_by, schedule_id, log_path
                FROM runs
                WHERE run_id = ?;
                """,
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_run(row)

    def update_run_status(
        self,
        run_id: str,
        *,
        status: str,
        started_at: str | None = None,
        finished_at: str | None = None,
        exit_code: int | None = None,
        error_text: str | None = None,
    ) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE runs SET
                      status = ?,
                      started_at = COALESCE(?, started_at),
                      finished_at = COALESCE(?, finished_at),
                      exit_code = ?,
                      error_text = ?
                    WHERE run_id = ?;
                    """,
                    (status, started_at, finished_at, exit_code, error_text, run_id),
                )

    def set_run_process_group(self, run_id: str, pgid: int | None) -> None:
        """Remember the process group a run's job runs in (None once it's done)."""
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("UPDATE runs SET process_group = ? WHERE run_id = ?;", (pgid, run_id))

    def set_run_warning(self, run_id: str, warning: str | None) -> None:
        """Note that a run finished but didn't do all it set out to (None clears it)."""
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("UPDATE runs SET warning_text = ? WHERE run_id = ?;", (warning, run_id))

    def set_run_results(self, run_id: str, results: list[dict[str, Any]]) -> None:
        """Store the structured results a run reported (replaces any earlier set)."""
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO run_results(run_id, results_json, created_at) VALUES(?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET results_json = excluded.results_json,
                      created_at = excluded.created_at;
                    """,
                    (run_id, json.dumps(results, ensure_ascii=False, default=str), utc_now_iso()),
                )

    def get_run_results(self, run_id: str) -> list[dict[str, Any]] | None:
        """Return a run's stored results, or None if it recorded none."""
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT results_json FROM run_results WHERE run_id = ?;", (run_id,)).fetchone()
        if row is None:
            return None
        value = json.loads(row["results_json"])
        return value if isinstance(value, list) else []

    def job_may_be_running(self, run_id: str) -> bool:
        """Whether the job of a run left by an earlier server may still be writing its results."""
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT process_group FROM runs WHERE run_id = ?;", (run_id,)).fetchone()
        return bool(row and row["process_group"]) and _may_be_running(int(row["process_group"]), run_id)

    def recover_interrupted_runs(self) -> int:
        """Close out runs that a previous process left unfinished.

        The run queue lives in memory, so after a restart nothing will ever
        pick up a queued run or finish a running one. Without this they show
        as active forever. A job a crashed server left running is ended first,
        so it can't keep writing beside a new run. Returns how many rows were
        updated.
        """
        with self._connect(readonly=True) as conn:
            orphans = conn.execute(
                "SELECT run_id, process_group FROM runs WHERE status = 'running' AND process_group IS NOT NULL;"
            ).fetchall()
        for row in orphans:
            if end_process_group(int(row["process_group"]), str(row["run_id"])):
                logger.warning("Ended run %s, left running by an earlier CookDex", row["run_id"])
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                running = conn.execute(
                    """
                    UPDATE runs SET status = 'failed', finished_at = ?,
                      error_text = 'CookDex restarted while this run was in progress. Check Mealie before running it again.'
                    WHERE status = 'running';
                    """,
                    (now,),
                ).rowcount
                queued = conn.execute(
                    """
                    UPDATE runs SET status = 'canceled', finished_at = ?,
                      error_text = 'CookDex restarted before this run started.'
                    WHERE status = 'queued';
                    """,
                    (now,),
                ).rowcount
        return int(running or 0) + int(queued or 0)

    def update_run_log_size(self, run_id: str, size_bytes: int) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE run_logs SET size_bytes = ?, updated_at = ? WHERE run_id = ?;",
                    (size_bytes, now, run_id),
                )

    def list_task_policies(self) -> dict[str, dict[str, Any]]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT task_id, allow_dangerous, updated_at FROM task_policies ORDER BY task_id ASC;"
            ).fetchall()
        payload: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload[str(row["task_id"])] = {
                "allow_dangerous": bool(row["allow_dangerous"]),
                "updated_at": str(row["updated_at"]),
            }
        return payload

    def set_task_policy(self, task_id: str, allow_dangerous: bool) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO task_policies(task_id, allow_dangerous, updated_at)
                    VALUES(?, ?, ?)
                    ON CONFLICT(task_id) DO UPDATE SET
                      allow_dangerous=excluded.allow_dangerous,
                      updated_at=excluded.updated_at;
                    """,
                    (task_id, 1 if allow_dangerous else 0, now),
                )

    @staticmethod
    def _schedule_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "schedule_id": str(row["schedule_id"]),
            "name": str(row["name"]),
            "task_id": str(row["task_id"]),
            "schedule_kind": str(row["schedule_kind"]),
            "schedule_data": json.loads(str(row["schedule_data_json"]) or "{}"),
            "options": json.loads(str(row["options_json"]) or "{}"),
            "enabled": bool(row["enabled"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "last_enqueued_at": row["last_enqueued_at"],
            "validation_error": row["validation_error"],
        }

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT schedule_id, name, task_id, schedule_kind, schedule_data_json, options_json, enabled,
                       created_at, updated_at, last_enqueued_at, validation_error
                FROM schedules
                ORDER BY created_at DESC;
                """
            ).fetchall()
        return [self._schedule_row(row) for row in rows]

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT schedule_id, name, task_id, schedule_kind, schedule_data_json, options_json, enabled,
                       created_at, updated_at, last_enqueued_at, validation_error
                FROM schedules
                WHERE schedule_id = ?;
                """,
                (schedule_id,),
            ).fetchone()
        return None if row is None else self._schedule_row(row)

    def create_schedule(
        self,
        schedule_id: str,
        name: str,
        task_id: str,
        schedule_kind: str,
        schedule_data: dict[str, Any],
        options: dict[str, Any],
        enabled: bool,
        validation_error: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO schedules(
                      schedule_id, name, task_id, schedule_kind, schedule_data_json, options_json, enabled,
                      created_at, updated_at, last_enqueued_at, validation_error
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?);
                    """,
                    (
                        schedule_id,
                        name,
                        task_id,
                        schedule_kind,
                        json.dumps(schedule_data, sort_keys=True),
                        json.dumps(options, sort_keys=True),
                        1 if enabled else 0,
                        now,
                        now,
                        validation_error,
                    ),
                )
        return self.get_schedule(schedule_id) or {}

    def update_schedule(
        self,
        schedule_id: str,
        *,
        name: str,
        task_id: str,
        schedule_kind: str,
        schedule_data: dict[str, Any],
        options: dict[str, Any],
        enabled: bool,
        validation_error: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE schedules SET
                      name = ?,
                      task_id = ?,
                      schedule_kind = ?,
                      schedule_data_json = ?,
                      options_json = ?,
                      enabled = ?,
                      validation_error = ?,
                      updated_at = ?
                    WHERE schedule_id = ?;
                    """,
                    (
                        name,
                        task_id,
                        schedule_kind,
                        json.dumps(schedule_data, sort_keys=True),
                        json.dumps(options, sort_keys=True),
                        1 if enabled else 0,
                        validation_error,
                        now,
                        schedule_id,
                    ),
                )
        return self.get_schedule(schedule_id) or {}

    def set_schedule_validation_error(self, schedule_id: str, validation_error: str | None) -> bool:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                result = conn.execute(
                    """
                    UPDATE schedules
                    SET validation_error = ?, updated_at = ?
                    WHERE schedule_id = ?;
                    """,
                    (validation_error, now, schedule_id),
                )
                return int(result.rowcount or 0) > 0

    def delete_schedule(self, schedule_id: str) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM schedules WHERE schedule_id = ?;", (schedule_id,))

    def touch_schedule_enqueue(self, schedule_id: str) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE schedules SET last_enqueued_at = ?, updated_at = ? WHERE schedule_id = ?;",
                    (now, now, schedule_id),
                )

    def list_settings(self) -> dict[str, Any]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings ORDER BY key ASC;").fetchall()
        payload: dict[str, Any] = {}
        for row in rows:
            payload[str(row["key"])] = json.loads(str(row["value_json"]))
        return payload

    def set_settings(self, settings: dict[str, Any]) -> None:
        if not settings:
            return
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                for key, value in settings.items():
                    conn.execute(
                        """
                        INSERT INTO app_settings(key, value_json, updated_at)
                        VALUES(?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                          value_json=excluded.value_json,
                          updated_at=excluded.updated_at;
                        """,
                        (key, json.dumps(value), now),
                    )

    def delete_setting(self, key: str) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM app_settings WHERE key = ?;", (key,))

    def list_encrypted_secrets(self) -> dict[str, str]:
        with self._connect(readonly=True) as conn:
            rows = conn.execute("SELECT key, encrypted_value FROM secrets ORDER BY key ASC;").fetchall()
        return {str(row["key"]): str(row["encrypted_value"]) for row in rows}

    def set_secret(self, key: str, encrypted_value: str) -> None:
        now = utc_now_iso()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO secrets(key, encrypted_value, updated_at)
                    VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                      encrypted_value=excluded.encrypted_value,
                      updated_at=excluded.updated_at;
                    """,
                    (key, encrypted_value, now),
                )

    def delete_secret(self, key: str) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM secrets WHERE key = ?;", (key,))

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "task_id": str(row["task_id"]),
            "status": str(row["status"]),
            "options": json.loads(str(row["options_json"]) or "{}"),
            "created_at": str(row["created_at"]),
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "exit_code": row["exit_code"],
            "error": row["error_text"],
            "warning": row["warning_text"],
            "triggered_by": str(row["triggered_by"]),
            "schedule_id": row["schedule_id"],
            "log_path": str(row["log_path"]),
        }

    # ── Metric cache ─────────────────────────────────────────────────

    def cache_get(self, key: str) -> Any | None:
        """Return cached value if still within TTL, else None."""
        import time as _time
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT value_json, computed_at, ttl_seconds FROM metric_cache WHERE key = ?;",
                (key,),
            ).fetchone()
        if row is None:
            return None
        age = _time.time() - float(row["computed_at"])
        if age > int(row["ttl_seconds"]):
            return None
        return json.loads(str(row["value_json"]))

    def cache_set(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        """Store a value in the metric cache."""
        import time as _time
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO metric_cache(key, value_json, computed_at, ttl_seconds)
                    VALUES(?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                      value_json=excluded.value_json,
                      computed_at=excluded.computed_at,
                      ttl_seconds=excluded.ttl_seconds;
                    """,
                    (key, json.dumps(value, ensure_ascii=False), _time.time(), ttl_seconds),
                )

    def cache_invalidate_all(self) -> None:
        """Remove all cached metrics (e.g. after a task run completes)."""
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM metric_cache;")

    # ── Documents ─────────────────────────────────────────────────────

    def get_document(self, key: str) -> Any | None:
        """Return the stored JSON document for *key*, or None when absent."""
        with self._connect(readonly=True) as conn:
            row = conn.execute("SELECT data_json FROM documents WHERE key = ?;", (key,)).fetchone()
        if row is None:
            return None
        return json.loads(row["data_json"])

    def set_document(self, key: str, value: Any) -> None:
        """Create or replace the JSON document stored under *key*."""
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO documents(key, data_json, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at;
                    """,
                    (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
                )

    # ── Retired features ──────────────────────────────────────────────

    def retire_managed_taxonomy(self, export_dir: Path) -> Path | None:
        """Export and drop CookDex's old managed taxonomy copy and editor draft.

        Organize edits the recipe manager directly now. Anything the old copy
        held is written to a JSON file in *export_dir* first (same sections as
        an Organize export, so it can be imported there). Returns the file, or
        None when there was nothing to retire.
        """
        draft_key = "taxonomy_workspace_draft"
        with self._write_lock:
            with self._connect() as conn:
                has_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'taxonomy';"
                ).fetchone()
                sections: dict[str, list[dict[str, Any]]] = {}
                if has_table:
                    for row in conn.execute(
                        "SELECT collection, name, data_json FROM taxonomy ORDER BY collection, position, id;"
                    ).fetchall():
                        entry = {"name": row["name"], **json.loads(row["data_json"] or "{}")}
                        sections.setdefault(str(row["collection"]), []).append(entry)
                draft_row = conn.execute("SELECT data_json FROM documents WHERE key = ?;", (draft_key,)).fetchone()
                if not has_table and draft_row is None:
                    return None
                path: Path | None = None
                if sections or draft_row is not None:
                    export_dir.mkdir(parents=True, exist_ok=True)
                    stamp = utc_now_iso().replace(":", "").replace("-", "")[:15]
                    path = export_dir / f"retired-managed-taxonomy-{stamp}.json"
                    document: dict[str, Any] = {
                        "format": "cookdex-taxonomy",
                        "version": 1,
                        "exported_at": utc_now_iso(),
                        "source": "CookDex's managed taxonomy copy, retired when Organize replaced the Taxonomy Editor",
                        **sections,
                    }
                    if draft_row is not None:
                        document["unpublished_draft"] = json.loads(draft_row["data_json"])
                    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                conn.execute("DROP TABLE IF EXISTS taxonomy;")
                conn.execute("DELETE FROM documents WHERE key = ?;", (draft_key,))
        return path

    def retire_schedules(self, retired: dict[str, str]) -> int:
        """Turn off schedules for retired tasks and record why. Returns how many changed."""
        if not retired:
            return 0
        changed = 0
        with self._write_lock:
            with self._connect() as conn:
                for task_id, reason in retired.items():
                    changed += conn.execute(
                        """
                        UPDATE schedules SET enabled = 0, validation_error = ?, updated_at = ?
                        WHERE task_id = ? AND (enabled = 1 OR COALESCE(validation_error, '') <> ?);
                        """,
                        (reason, utc_now_iso(), task_id, reason),
                    ).rowcount
        return changed
