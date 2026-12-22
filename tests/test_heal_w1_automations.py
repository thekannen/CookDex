"""Automations, approvals and schedules: who can start what, and what an approval covers."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from cookdex import workflow_runner
from cookdex.webui_server import automations as store
from cookdex.webui_server.state import StateStore
from cookdex.webui_server.tasks import WORKFLOW_TASK, TaskRegistry, policy_key
from tests.webapp import CSRF as _CSRF
from tests.webapp import login as _login
from tests.webapp import login_as as _login_as
from tests.webapp import make_app as _make_app

API = "/cookdex/api/v1"
START = "2030-01-06T08:00:00Z"
EDITOR = ("editor", "Editor-pass01")


class FakeScheduler:
    def __init__(self, state: StateStore | None = None):
        self.state = state
        self.deleted, self.created = [], []

    def delete_schedule(self, schedule_id):
        self.deleted.append(schedule_id)
        if self.state is not None:
            self.state.delete_schedule(schedule_id)
        return True

    def create_schedule(self, payload):
        self.created.append(payload)
        return {"schedule_id": f"new-{len(self.created)}"}


def _state(tmp_path: Path) -> tuple[StateStore, TaskRegistry]:
    state = StateStore(tmp_path / "state.db")
    registry = TaskRegistry()
    state.initialize(registry.task_ids)
    return state, registry


def _schedule(state, schedule_id, task_id, options, **data):
    state.create_schedule(
        schedule_id=schedule_id, name=schedule_id, task_id=task_id, schedule_kind="interval",
        schedule_data={"seconds": 86400, "start_at": START, **data}, options=options, enabled=True, validation_error=None,
    )


def _fake_enqueue(app):
    queued = []

    def enqueue(**kwargs):
        queued.append(kwargs)
        return {"run_id": f"r{len(queued)}", "status": "queued", **kwargs}

    app.state.services.runner.enqueue = enqueue
    return queued


def _add_editor(client):
    created = client.post(f"{API}/users", json={"username": EDITOR[0], "password": EDITOR[1], "role": "editor"}, headers=_CSRF)
    assert created.status_code in (200, 201), created.text


def _by_name(listing, name):
    return next(item for item in listing["items"] if item["name"] == name)


# ── Only the automations routes can queue an automation ────────────────────


def test_only_the_automations_routes_can_queue_an_automation(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        queued = _fake_enqueue(app)
        _login(client)
        backup = next(i for i in client.get(f"{API}/automations").json()["items"] if i["builtin"] == "nightly-backup")
        on = client.post(f"{API}/automations/{backup['id']}/enabled",
                         json={"enabled": True, "start_at": START, "allow_changes": True}, headers=_CSRF)
        assert on.status_code == 200, on.text
        _add_editor(client)
        _login_as(client, *EDITOR)

        # Same id as the approved automation, other steps.
        swapped = {"workflow": {"id": backup["id"], "name": "x", "mode": "apply", "backup_first": False,
                                "steps": [{"task_id": "clean-recipes", "options": {}}]}}
        run = client.post(f"{API}/runs", json={"task_id": WORKFLOW_TASK, "options": swapped}, headers=_CSRF)
        assert run.status_code == 403
        made = client.post(f"{API}/schedules", json={"name": "x", "task_id": WORKFLOW_TASK, "kind": "interval",
                                                      "seconds": 3600, "options": swapped}, headers=_CSRF)
        assert made.status_code == 403
        owned = next(s for s in client.get(f"{API}/schedules").json()["items"] if s["task_id"] == WORKFLOW_TASK)
        patched = client.patch(f"{API}/schedules/{owned['schedule_id']}", json={"options": swapped}, headers=_CSRF)
        assert patched.status_code == 403
        assert queued == []
        kept = next(s for s in client.get(f"{API}/schedules").json()["items"] if s["schedule_id"] == owned["schedule_id"])
        assert kept["options"]["workflow"]["steps"] == backup["steps"]

        # The automations route still runs it, from what is saved.
        started = client.post(f"{API}/automations/{backup['id']}/run", json={}, headers=_CSRF)
        assert started.status_code == 202, started.text
        assert queued[0]["options"]["workflow"]["steps"] == backup["steps"]


def test_an_automations_schedule_is_changed_only_from_the_automations_routes(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        check = next(i for i in client.get(f"{API}/automations").json()["items"] if i["builtin"] == "weekly-check")
        client.post(f"{API}/automations/{check['id']}/enabled", json={"enabled": True}, headers=_CSRF)
        _add_editor(client)
        _login_as(client, *EDITOR)
        [owned] = client.get(f"{API}/schedules").json()["items"]
        sid = owned["schedule_id"]
        assert client.patch(f"{API}/schedules/{sid}", json={"enabled": False}, headers=_CSRF).status_code == 403
        assert client.patch(f"{API}/schedules/{sid}", json={"name": "renamed"}, headers=_CSRF).status_code == 403
        assert client.delete(f"{API}/schedules/{sid}", headers=_CSRF).status_code == 403
        [kept] = client.get(f"{API}/schedules").json()["items"]
        assert kept["schedule_id"] == sid and kept["enabled"] and kept["name"] == owned["name"]

        # The Automations routes still switch it off, on, and remove it with the automation.
        off = client.post(f"{API}/automations/{check['id']}/enabled", json={"enabled": False}, headers=_CSRF)
        assert off.status_code == 200 and client.get(f"{API}/schedules").json()["items"] == []
        on = client.post(f"{API}/automations/{check['id']}/enabled", json={"enabled": True}, headers=_CSRF)
        assert on.status_code == 200 and len(client.get(f"{API}/schedules").json()["items"]) == 1
        assert client.delete(f"{API}/automations/{check['id']}", headers=_CSRF).status_code == 200
        assert client.get(f"{API}/schedules").json()["items"] == []


def test_plain_schedules_can_still_be_deleted(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        made = client.post(f"{API}/schedules", json={"name": "h", "task_id": "health-check", "kind": "interval",
                                                      "seconds": 3600, "options": {}}, headers=_CSRF)
        assert client.delete(f"{API}/schedules/{made.json()['schedule_id']}", headers=_CSRF).status_code == 200
        assert client.delete(f"{API}/schedules/missing", headers=_CSRF).status_code == 404


def test_an_approval_covers_the_steps_it_was_given(tmp_path: Path):
    state, _ = _state(tmp_path)
    record = store.new_record(store.BUILTINS[0])
    store.set_approved(state, record, True)
    assert store.is_approved(state, record)
    for change in ({"steps": [{"task_id": "clean-recipes", "options": {}}]}, {"backup_first": True}, {"mode": "preview"},
                   {"stop_on_error": False}):
        assert not store.is_approved(state, {**record, **change})
    # A new name isn't a new job.
    assert store.is_approved(state, {**record, "name": "Renamed"})
    # One approval per automation: approving a new version drops the old one.
    changed = {**record, "steps": [{"task_id": "mealie-backup", "options": {"keep": 3}}]}
    store.set_approved(state, changed, True)
    assert store.is_approved(state, changed) and not store.is_approved(state, record)


def test_a_schedule_with_changed_steps_doesnt_run_on_an_old_approval(tmp_path: Path):
    from unittest.mock import MagicMock

    from cookdex.webui_server.scheduler import SchedulerService

    state, registry = _state(tmp_path)
    record = store.new_record(store.BUILTINS[0])
    store.set_approved(state, record, True)
    swapped = store.workflow_options({**record, "steps": [{"task_id": "clean-recipes", "options": {}}]})
    _schedule(state, "s1", WORKFLOW_TASK, swapped)
    runner = MagicMock()
    service = SchedulerService(state=state, runner=runner, registry=registry, sqlite_path=str(tmp_path / "state.db"))
    service._fire_schedule("s1")
    runner.enqueue.assert_not_called()
    assert "aren't approved" in runner.record_skipped.call_args.args[3]

    _schedule(state, "s2", WORKFLOW_TASK, store.workflow_options(record))
    service._fire_schedule("s2")
    assert runner.enqueue.call_count == 1


def test_approvals_from_earlier_releases_cover_the_automation_as_saved(tmp_path: Path):
    state, registry = _state(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    doc = store.load(state)
    backup = next(r for r in doc["items"].values() if r["builtin"] == "nightly-backup")
    state.set_task_policy(f"workflow:{backup['id']}", True)  # how earlier releases kept it
    assert store.migrate(state, FakeScheduler(state), registry) is None
    assert store.is_approved(state, backup)
    assert not state.list_task_policies()[f"workflow:{backup['id']}"]["allow_dangerous"]
    assert not store.is_approved(state, {**backup, "steps": [{"task_id": "clean-recipes", "options": {}}]})


def test_an_owner_who_changes_an_approved_automation_approves_it_again(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        backup = next(i for i in client.get(f"{API}/automations").json()["items"] if i["builtin"] == "nightly-backup")
        client.post(f"{API}/automations/{backup['id']}/enabled",
                    json={"enabled": True, "start_at": START, "allow_changes": True}, headers=_CSRF)
        body = {k: backup[k] for k in ("name", "description", "trigger", "mode", "backup_first", "stop_on_error")}
        body.update(enabled=True, steps=[{"task_id": "mealie-backup", "options": {"keep": 2}}])
        asked = client.put(f"{API}/automations/{backup['id']}", json=body, headers=_CSRF)
        assert asked.status_code == 409 and asked.json()["detail"] == "approval_required"
        allowed = client.put(f"{API}/automations/{backup['id']}", json={**body, "allow_changes": True}, headers=_CSRF)
        assert _by_name(allowed.json(), backup["name"])["approved"] is True


def test_an_editors_refused_edit_leaves_the_approval_alone(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        backup = next(i for i in client.get(f"{API}/automations").json()["items"] if i["builtin"] == "nightly-backup")
        client.post(f"{API}/automations/{backup['id']}/enabled",
                    json={"enabled": True, "start_at": START, "allow_changes": True}, headers=_CSRF)
        _add_editor(client)
        _login_as(client, *EDITOR)
        body = {k: backup[k] for k in ("name", "description", "trigger", "mode", "backup_first", "stop_on_error")}
        body.update(enabled=True, steps=[{"task_id": "mealie-backup", "options": {"keep": 2}}])
        refused = client.put(f"{API}/automations/{backup['id']}", json=body, headers=_CSRF)
        assert refused.status_code == 403
        listing = client.get(f"{API}/automations").json()
        assert _by_name(listing, backup["name"])["approved"] is True


# ── Schedules made into automations never do more than they did ─────────────


def test_an_adopted_maintenance_schedule_doesnt_start_cleaning_up(tmp_path: Path):
    state, registry = _state(tmp_path)
    state.set_task_policy("data-maintenance", True)
    _schedule(state, "parse-only", "data-maintenance", {"dry_run": False, "apply_cleanups": False})
    _schedule(state, "unset", "data-maintenance", {"dry_run": False})
    _schedule(state, "dry-but-clean", "data-maintenance", {"apply_cleanups": True})
    store.migrate(state, FakeScheduler(state), registry)
    adopted = {r["name"]: r for r in store.load(state)["items"].values() if r["description"] == store.ADOPTED}

    for name in ("parse-only", "unset"):
        record = adopted[name]
        assert record["mode"] == "apply"
        assert record["steps"][0]["options"]["apply_cleanups"] is False
        [step] = workflow_runner.plan(store.workflow_options(record)["workflow"], registry)
        assert "--apply-cleanups" not in step["execution"].command
        assert store.is_approved(state, record)  # it does just what the schedule did

    # Applying this one would also write what the schedule only previewed.
    assert adopted["dry-but-clean"]["mode"] == "apply"
    assert not store.is_approved(state, adopted["dry-but-clean"])


def test_a_step_keeps_its_own_cleanup_setting_when_the_automation_applies():
    registry = TaskRegistry()
    task = registry.get("data-maintenance")
    assert workflow_runner.step_options(task, {"apply_cleanups": False}, apply=True)["apply_cleanups"] is False
    assert workflow_runner.step_options(task, {}, apply=True)["apply_cleanups"] is True
    assert "apply_cleanups" not in workflow_runner.step_options(task, {"apply_cleanups": True}, apply=False)


def test_automations_converted_wrongly_before_are_repaired(tmp_path: Path):
    state, registry = _state(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    doc = store.load(state)
    wrong = store.new_record({"name": "Old pipeline"}, mode="apply", description=store.ADOPTED, enabled=True,
                             trigger={"type": "interval", "seconds": 3600, "start_at": START},
                             steps=[{"task_id": "data-maintenance", "options": {}}])
    backup = store.new_record({"name": "Old backup"}, mode="preview", description=store.ADOPTED,
                              steps=[{"task_id": "mealie-backup", "options": {}}])
    for record in (wrong, backup):
        doc["items"][record["id"]] = record
        doc["order"].append(record["id"])
    doc.pop("adopted_repaired")  # as saved by an earlier release
    store.save(state, doc)
    state.set_task_policy(f"workflow:{wrong['id']}", True)
    state.set_task_policy("mealie-backup", True)

    store.migrate(state, FakeScheduler(state), registry)
    items = store.load(state)["items"]
    repaired = items[wrong["id"]]
    assert repaired["steps"][0]["options"] == {"apply_cleanups": False}
    # It does less than before, so it stays approved, for what it does now.
    assert store.is_approved(state, repaired)
    assert not store.is_approved(state, wrong)
    assert repaired["notices"] == [store.NOTICE_NO_CLEANUPS]
    # A backup that previews would skip the backup, so it applies now.
    assert items[backup["id"]]["mode"] == "apply"
    assert store.is_approved(state, items[backup["id"]])


# ── Previews skip jobs that can't be previewed ─────────────────────────────


def test_a_preview_skips_jobs_with_no_preview(monkeypatch, capsys):
    spec = {"name": "Mixed", "mode": "preview", "steps": [
        {"task_id": "mealie-backup", "options": {"keep": 3}},
        {"task_id": "recipe-restore", "options": {"ids": ["saved-1"]}},
        {"task_id": "slug-repair", "options": {}},
    ]}
    steps = workflow_runner.plan(spec, TaskRegistry())
    assert [step["skip"] for step in steps] == [True, True, False]
    calls, code = _run_main(monkeypatch, spec)
    assert code == 0
    assert [command[2] for command, _env in calls] == ["cookdex.slug_repair"]
    out = capsys.readouterr().out
    assert "[done] Step 1: Mealie Backup skipped, because it can't be previewed." in out
    assert '[step] {"index": 2' in out


def test_a_preview_runs_read_only_jobs_and_skips_only_the_backup(monkeypatch):
    spec = {"name": "Weekly", "mode": "preview", "steps": [
        {"task_id": "health-check", "options": {}},
        {"task_id": "clean-recipes", "options": {}},
        {"task_id": "mealie-backup", "options": {}},
    ]}
    calls, code = _run_main(monkeypatch, spec)
    assert code == 0
    assert len(calls) == 2 and all(env["DRY_RUN"] == "true" for _, env in calls)
    assert [step["skip"] for step in workflow_runner.plan(spec, TaskRegistry())] == [False, False, True]


def test_previews_skip_only_jobs_that_write_anyway():
    from tests.test_task_pipeline_dry_run import MINIMAL_OPTIONS

    registry = TaskRegistry()
    skipped = set()
    for task_id in registry.task_ids:
        if task_id == WORKFLOW_TASK:
            continue
        [step] = workflow_runner.plan({"mode": "preview", "steps": [{"task_id": task_id, "options": MINIMAL_OPTIONS.get(task_id, {})}]}, registry)
        if step["skip"]:
            skipped.add(task_id)
    assert skipped == {"mealie-backup", "recipe-restore"}


def test_no_read_only_step_of_a_standard_automation_is_skipped():
    registry = TaskRegistry()
    for template in store.BUILTINS:
        record = store.new_record(template)
        for mode in ("preview", record["mode"]):
            for step in workflow_runner.plan(store.workflow_options(record, mode=mode)["workflow"], registry):
                assert step["skip"] == (mode == "preview" and step["task_id"] == "mealie-backup"), (template["builtin"], step["task_id"])


def test_an_approved_nightly_backup_keeps_running_after_upgrade(tmp_path: Path):
    from unittest.mock import MagicMock

    from cookdex.webui_server.scheduler import SchedulerService

    state, registry = _state(tmp_path)
    runner = MagicMock()
    service = SchedulerService(state=state, runner=runner, registry=registry, sqlite_path=str(tmp_path / "state.db"))
    store.migrate(state, service, registry)
    # As an earlier release left it: switched on, its schedule made, approved by id alone.
    doc = store.load(state)
    backup = next(r for r in doc["items"].values() if r["builtin"] == "nightly-backup")
    backup["enabled"] = True
    store.sync_schedule(service, backup)
    doc.pop("adopted_repaired")
    store.save(state, doc)
    state.set_task_policy(f"workflow:{backup['id']}", True)

    store.migrate(state, service, registry)
    after = store.load(state)["items"][backup["id"]]
    assert after["schedule_id"] == backup["schedule_id"] and store.is_approved(state, after)
    service._fire_schedule(backup["schedule_id"])
    runner.record_skipped.assert_not_called()
    assert runner.enqueue.call_args.kwargs["task_id"] == WORKFLOW_TASK


# ── One save at a time; leftover schedules go ──────────────────────────────


def test_schedules_no_automation_owns_are_removed_at_start(tmp_path: Path):
    state, registry = _state(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    _schedule(state, "orphan", WORKFLOW_TASK, {"workflow": {"id": "gone", "steps": []}})
    scheduler = FakeScheduler(state)
    store.migrate(state, scheduler, registry)
    assert scheduler.deleted == ["orphan"]
    assert state.get_schedule("orphan") is None


def test_saves_hold_the_automations_lock(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    seen = []
    real_save = store.save

    def save(state, doc):
        seen.append(store.LOCK._is_owned())
        real_save(state, doc)

    monkeypatch.setattr(store, "save", save)
    with TestClient(app) as client:
        _login(client)
        body = {"name": "Tidy", "trigger": {"type": "manual"}, "steps": [{"task_id": "slug-repair", "options": {}}]}
        assert client.post(f"{API}/automations", json=body, headers=_CSRF).status_code == 201
    assert seen and all(seen)


# ── Plain schedules and backups ────────────────────────────────────────────


def test_plain_schedules_run_at_most_every_five_minutes(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        body = {"name": "fast", "task_id": "health-check", "kind": "interval", "seconds": 1, "options": {}}
        assert client.post(f"{API}/schedules", json=body, headers=_CSRF).status_code == 422
        made = client.post(f"{API}/schedules", json={**body, "seconds": 300}, headers=_CSRF)
        assert made.status_code == 201, made.text
        patched = client.patch(f"{API}/schedules/{made.json()['schedule_id']}", json={"seconds": 60}, headers=_CSRF)
        assert patched.status_code == 422


def test_editors_need_approval_to_make_a_backup(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        queued = _fake_enqueue(app)
        _login(client)
        # An owner backs up without a confirm step.
        assert client.post(f"{API}/runs", json={"task_id": "mealie-backup", "options": {}}, headers=_CSRF).status_code == 202
        _add_editor(client)
        _login_as(client, *EDITOR)
        refused = client.post(f"{API}/runs", json={"task_id": "mealie-backup", "options": {}, "confirmed": True}, headers=_CSRF)
        assert refused.status_code == 403
        sched = client.post(f"{API}/schedules", json={"name": "b", "task_id": "mealie-backup", "kind": "interval",
                                                       "seconds": 3600, "options": {}}, headers=_CSRF)
        assert sched.status_code == 403
        assert len(queued) == 1


# ── Scheduler timing ───────────────────────────────────────────────────────


def _service(tmp_path):
    from unittest.mock import MagicMock

    from cookdex.webui_server.scheduler import SchedulerService

    state, registry = _state(tmp_path)
    runner = MagicMock()
    return state, runner, SchedulerService(state=state, runner=runner, registry=registry, sqlite_path=str(tmp_path / "state.db"))


def test_a_schedule_changed_after_its_due_time_doesnt_catch_up(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    state, runner, service = _service(tmp_path)
    three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3, hours=2)).isoformat().replace("+00:00", "Z")
    _schedule(state, "edited", "health-check", {}, start_at=three_days_ago, run_if_missed=True)
    with state._connect() as conn:
        # Made long ago, last changed (edited or switched back on) a minute ago.
        conn.execute("UPDATE schedules SET created_at = ?, updated_at = ?;",
                     ("2000-01-01T00:00:00Z", (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()))
    service._restore_from_db()
    runner.enqueue.assert_not_called()


def test_an_interval_without_a_start_counts_from_its_last_run(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    state, _runner, service = _service(tmp_path)
    state.create_schedule(
        schedule_id="hourly", name="hourly", task_id="health-check", schedule_kind="interval",
        schedule_data={"seconds": 3600}, options={}, enabled=True, validation_error=None,
    )
    last = datetime.now(timezone.utc) - timedelta(minutes=50)
    with state._connect() as conn:
        conn.execute("UPDATE schedules SET last_enqueued_at = ?;", (last.isoformat(),))
    service._restore_from_db()
    service.scheduler.start(paused=True)
    try:
        next_run = service.scheduler.get_job("hourly").next_run_time
        assert abs((next_run - (last + timedelta(hours=1))).total_seconds()) < 2
    finally:
        service.scheduler.shutdown(wait=False)


def test_a_schedule_waits_for_its_last_run_to_finish(tmp_path: Path):
    state, runner, service = _service(tmp_path)
    _schedule(state, "busy", "health-check", {})
    state.create_run("r1", "health-check", {}, "scheduler", "busy", str(tmp_path / "r1.log"))
    service._fire_schedule("busy")
    runner.enqueue.assert_not_called()
    assert "hasn't finished" in runner.record_skipped.call_args.args[3]
    state.update_run_status("r1", status="succeeded", finished_at="2030-01-01T00:00:00Z")
    service._fire_schedule("busy")
    assert runner.enqueue.call_count == 1


# ── Log tail ───────────────────────────────────────────────────────────────


def test_the_log_tail_returns_where_to_read_next(tmp_path: Path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        log = tmp_path / "big.log"
        log.write_bytes(b"a" * 200_000 + b"b" * 1_000)
        app.state.services.state.create_run("big", "health-check", {}, "admin", None, str(log))
        first = client.get(f"{API}/runs/big/log/tail?offset=0").json()
        assert first["size"] == 200_000 and first["total"] == 201_000
        second = client.get(f"{API}/runs/big/log/tail?offset={first['size']}").json()
        assert second["content"] == "b" * 1_000 and second["size"] == 201_000


# ── workflow_runner.main ───────────────────────────────────────────────────


def _run_main(monkeypatch, spec, codes=None):
    calls = []
    codes = dict(codes or {})

    def run(command, env):
        calls.append((command, env))
        return codes.get(command[2], 0)

    monkeypatch.setattr(workflow_runner, "_run", run)
    monkeypatch.setenv(workflow_runner.WORKFLOW_ENV, json.dumps(spec))
    monkeypatch.setattr(workflow_runner, "emit_summary", lambda summary: None)
    return calls, workflow_runner.main()


_BACKUP = ["-m", "cookdex.mealie_backup", "--kind", "pre-change"]


def test_applying_backs_up_before_the_first_writing_step(monkeypatch):
    spec = {"name": "Tidy", "mode": "apply", "steps": [{"task_id": "health-check", "options": {}}, {"task_id": "slug-repair", "options": {}}]}
    calls, code = _run_main(monkeypatch, spec)
    assert calls[0][0][1:] == _BACKUP and calls[0][1]["DRY_RUN"] == "false"
    assert [command[2] for command, _ in calls[1:]] == ["cookdex.data_maintenance", "cookdex.slug_repair"]
    assert calls[-1][1]["DRY_RUN"] == "false"
    assert code == 0


def test_a_failed_backup_runs_no_step(monkeypatch):
    spec = {"name": "Tidy", "mode": "apply", "steps": [{"task_id": "slug-repair", "options": {}}]}
    calls, code = _run_main(monkeypatch, spec, codes={"cookdex.mealie_backup": 3})
    assert [command[1:] for command, _ in calls] == [_BACKUP]
    assert code == 3


def test_a_preview_backs_up_nothing_and_every_step_is_dry(monkeypatch):
    spec = {"name": "Tidy", "mode": "preview", "backup_first": True,
            "steps": [{"task_id": "slug-repair", "options": {"dry_run": False}}, {"task_id": "yield-normalize", "options": {}}]}
    calls, code = _run_main(monkeypatch, spec)
    assert [command[2] for command, _ in calls] == ["cookdex.slug_repair", "cookdex.yield_normalizer"]
    assert all(env["DRY_RUN"] == "true" for _, env in calls)
    assert code == 0


def test_a_backup_step_isnt_backed_up_first(monkeypatch):
    spec = {"name": "Backup", "mode": "apply", "backup_first": True, "steps": [{"task_id": "mealie-backup", "options": {"keep": 7}}]}
    calls, code = _run_main(monkeypatch, spec)
    assert [command[1:] for command, _ in calls] == [["-m", "cookdex.mealie_backup", "--prune", "7"]]


def test_the_policy_key_names_the_automation_and_its_steps():
    record = store.new_record(store.BUILTINS[0])
    key = policy_key(WORKFLOW_TASK, store.workflow_options(record))
    assert key.startswith(f"workflow:{record['id']}:") and len(key.split(":")[-1]) == 16
    assert policy_key(WORKFLOW_TASK, {}) == "workflow:"


def test_the_listing_says_when_an_approval_was_withdrawn(tmp_path: Path, monkeypatch):
    """#241: an automation that is on but lost its approval has its scheduled runs skipped."""
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        backup = next(i for i in client.get(f"{API}/automations").json()["items"] if i["builtin"] == "nightly-backup")
        assert backup["approval_withdrawn"] is False
        on = client.post(f"{API}/automations/{backup['id']}/enabled",
                         json={"enabled": True, "start_at": START, "allow_changes": True}, headers=_CSRF)
        assert _by_name(on.json(), backup["name"])["approval_withdrawn"] is False

        state = app.state.services.state
        record = store.load(state)["items"][backup["id"]]
        store.set_approved(state, record, False)
        listed = _by_name(client.get(f"{API}/automations").json(), backup["name"])
        assert listed["enabled"] is True and listed["approved"] is False
        assert listed["approval_withdrawn"] is True

        off = client.post(f"{API}/automations/{backup['id']}/enabled", json={"enabled": False}, headers=_CSRF)
        assert _by_name(off.json(), backup["name"])["approval_withdrawn"] is False


def _upgraded_from_2026_11_4(tmp_path: Path):
    """An automations document as 2026.11.4 left it: no repair flags, a backup-only automation unapproved."""
    state, registry = _state(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    doc = store.load(state)
    doc.pop("adopted_repaired", None)
    doc.pop(store.BACKUP_APPROVALS_FLAG, None)

    def add(name, steps, **extra):
        record = {**store.new_record({"name": name, "trigger": {"type": "manual"}, "mode": "apply", "steps": steps}),
                  "enabled": True, **extra}
        doc["items"][record["id"]] = record
        doc["order"].append(record["id"])
        return record["id"]

    ids = {
        "backup": add("Backup", [{"task_id": "mealie-backup", "options": {}}], backup_first=False),
        "adopted": add("Adopted backup", [{"task_id": "mealie-backup", "options": {}}], description=store.ADOPTED, mode="preview"),
        "mixed": add("Backup and clean", [{"task_id": "mealie-backup", "options": {}}, {"task_id": "clean-recipes", "options": {}}]),
        "off": add("Off backup", [{"task_id": "mealie-backup", "options": {}}], enabled=False),
    }
    store.save(state, doc)
    return state, registry, ids


def test_backup_only_automations_keep_running_after_the_upgrade(tmp_path: Path):
    """R5: a backup didn't need approval in 2026.11.4; without one carried over, every run is skipped."""
    state, registry, ids = _upgraded_from_2026_11_4(tmp_path)
    items = store.load(state)["items"]
    assert not any(store.is_approved(state, items[rid]) for rid in ids.values())

    store.migrate(state, FakeScheduler(state), registry)
    items = store.load(state)["items"]
    assert store.is_approved(state, items[ids["backup"]])
    assert store.is_approved(state, items[ids["adopted"]])  # repaired to apply first, then carried over
    assert not store.is_approved(state, items[ids["mixed"]])  # it changes the library: an owner decides
    assert not store.is_approved(state, items[ids["off"]])

    # Once only: an approval withdrawn later stays withdrawn.
    store.set_approved(state, items[ids["backup"]], False)
    store.migrate(state, FakeScheduler(state), registry)
    assert not store.is_approved(state, store.load(state)["items"][ids["backup"]])


def test_a_trigger_is_saved_with_only_the_keys_it_uses(tmp_path: Path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)[0]
    trigger = {"type": "interval", "seconds": 3600, "start_at": "2026-12-01T08:00:00Z"}
    body = {"name": "Hourly check", "trigger": trigger, "steps": [{"task_id": "health-check", "options": {}}]}
    with TestClient(app) as client:
        _login(client)
        created = client.post("/cookdex/api/v1/automations", json=body, headers=_CSRF)
        assert created.status_code in (200, 201), created.text
    [saved] = [a for a in store.load(app.state.services.state)["items"].values() if a["name"] == "Hourly check"]
    assert saved["trigger"] == trigger
