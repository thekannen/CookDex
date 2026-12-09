"""Upgrading from 2026.11.4 needs nothing from the owner: automations CookDex
changes itself keep running (and say what changed)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from cookdex.webui_server import automations as store
from cookdex.webui_server.tasks import WORKFLOW_TASK, policy_key
from tests.test_heal_w1_automations import START, FakeScheduler, _state
from tests.webapp import CSRF, OWNER, login_as, make_app

API = "/cookdex/api/v1"


def _maintenance(doc, name="Old maintenance", **extra):
    """A Data Maintenance schedule as earlier releases adopted it: apply_cleanups dropped."""
    record = store.new_record(
        {"name": name},
        **{"mode": "apply", "description": store.ADOPTED, "enabled": True,
           "trigger": {"type": "interval", "seconds": 3600, "start_at": START},
           "steps": [{"task_id": "data-maintenance", "options": {}}], **extra},
    )
    doc["items"][record["id"]] = record
    doc["order"].append(record["id"])
    return record


def _from_2026_11_4(tmp_path: Path, *, approved=True):
    state, registry = _state(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    doc = store.load(state)
    for flag in ("adopted_repaired", store.REPAIR_APPROVALS_FLAG, store.BACKUP_APPROVALS_FLAG):
        doc.pop(flag, None)
    record = _maintenance(doc)
    store.save(state, doc)
    if approved:
        state.set_task_policy(f"workflow:{record['id']}", True)  # 2026.11.4 approved by id
    return state, registry, record["id"]


def test_an_upgrade_from_2026_11_4_keeps_the_repaired_automation_approved(tmp_path: Path):
    state, registry, rid = _from_2026_11_4(tmp_path)
    store.migrate(state, FakeScheduler(state), registry)
    record = store.load(state)["items"][rid]
    assert record["steps"][0]["options"] == {"apply_cleanups": False}
    assert record["enabled"] is True
    assert store.is_approved(state, record)
    assert record["notices"] == [store.NOTICE_NO_CLEANUPS]

    store.migrate(state, FakeScheduler(state), registry)
    assert store.load(state)["items"][rid] == record


def test_an_unapproved_automation_isnt_approved_by_the_repair(tmp_path: Path):
    state, registry, rid = _from_2026_11_4(tmp_path, approved=False)
    store.migrate(state, FakeScheduler(state), registry)
    record = store.load(state)["items"][rid]
    assert not store.is_approved(state, record)
    assert record["notices"] == [store.NOTICE_NO_CLEANUPS]


def _set_policy_time(tmp_path: Path, key: str, when: str) -> None:
    with sqlite3.connect(tmp_path / "state.db") as conn:
        conn.execute("UPDATE task_policies SET updated_at = ? WHERE task_id = ?", (when, key))


# Stamps are written outright, not taken from the clock: Windows' clock ticks
# about every 15 ms, so stamps taken a moment apart may be equal or not.
SAVED_ON_2026_11_4 = "2026-11-20T10:00:00.000000Z"
REPAIRED_AT = "2026-11-28T09:00:00.123456Z"


def _as_the_betas_left_it(tmp_path: Path, *, name="Old maintenance", saved=SAVED_ON_2026_11_4):
    """What 2026.12.1-beta.1/beta.2 did: repaired the steps, withdrew the
    approval and remade the schedule in the same step, with no note. The
    automation was last saved on 2026.11.4, unless *saved* says otherwise."""
    state, registry, rid = _from_2026_11_4(tmp_path)
    doc = store.load(state)
    record = doc["items"][rid]
    state.set_task_policy(f"workflow:{rid}", False)
    record["steps"][0]["options"] = {"apply_cleanups": False}
    state.create_schedule(
        schedule_id="beta-remade", name=name, task_id=WORKFLOW_TASK, schedule_kind="interval",
        schedule_data={"seconds": 3600, "start_at": START}, options=store.workflow_options(record),
        enabled=True, validation_error=None,
    )
    record["schedule_id"] = "beta-remade"
    record["updated_at"] = saved
    doc["adopted_repaired"] = True
    doc[store.BACKUP_APPROVALS_FLAG] = True
    store.save(state, doc)
    _set_policy_time(tmp_path, f"workflow:{rid}", REPAIRED_AT)
    with sqlite3.connect(tmp_path / "state.db") as conn:
        conn.execute("UPDATE schedules SET created_at = ? WHERE schedule_id = 'beta-remade'", (REPAIRED_AT,))
    return state, registry, rid


def test_an_approval_the_betas_withdrew_is_given_back_once(tmp_path: Path):
    state, registry, rid = _as_the_betas_left_it(tmp_path)
    assert not store.is_approved(state, store.load(state)["items"][rid])

    store.migrate(state, FakeScheduler(state), registry)
    record = store.load(state)["items"][rid]
    assert store.is_approved(state, record)
    assert record["notices"] == [store.NOTICE_NO_CLEANUPS]

    # Once only: an owner who withdraws it later is listened to.
    store.set_approved(state, record, False)
    store.migrate(state, FakeScheduler(state), registry)
    assert not store.is_approved(state, store.load(state)["items"][rid])


def test_an_automation_saved_in_the_same_clock_tick_is_still_given_back(tmp_path: Path):
    """A coarse clock can stamp the last save and the withdrawal alike; that is still before."""
    state, registry, rid = _as_the_betas_left_it(tmp_path, saved=REPAIRED_AT)
    store.migrate(state, FakeScheduler(state), registry)
    assert store.is_approved(state, store.load(state)["items"][rid])


def test_an_automation_saved_a_moment_after_the_withdrawal_is_left_alone(tmp_path: Path):
    state, registry, rid = _as_the_betas_left_it(tmp_path, saved="2026-11-28T09:00:00.123457Z")
    store.migrate(state, FakeScheduler(state), registry)
    assert not store.is_approved(state, store.load(state)["items"][rid])


def test_an_owners_own_withdrawal_is_left_alone(tmp_path: Path):
    """Withdrawn long before the schedule was remade: not the repair's doing."""
    state, registry, rid = _as_the_betas_left_it(tmp_path)
    _set_policy_time(tmp_path, f"workflow:{rid}", "2026-11-01T10:00:00Z")
    doc = store.load(state)
    doc["items"][rid]["updated_at"] = "2026-10-01T10:00:00Z"
    store.save(state, doc)
    store.migrate(state, FakeScheduler(state), registry)
    record = store.load(state)["items"][rid]
    assert not store.is_approved(state, record)
    assert "notices" not in record


def test_an_automation_saved_since_is_left_alone(tmp_path: Path):
    state, registry, rid = _as_the_betas_left_it(tmp_path)
    doc = store.load(state)
    doc["items"][rid]["updated_at"] = "2099-01-01T00:00:00Z"
    store.save(state, doc)
    store.migrate(state, FakeScheduler(state), registry)
    assert not store.is_approved(state, store.load(state)["items"][rid])


def test_a_decision_about_the_repaired_steps_is_left_alone(tmp_path: Path):
    state, registry, rid = _as_the_betas_left_it(tmp_path)
    record = store.load(state)["items"][rid]
    state.set_task_policy(policy_key(WORKFLOW_TASK, store.workflow_options(record)), False)
    store.migrate(state, FakeScheduler(state), registry)
    assert not store.is_approved(state, store.load(state)["items"][rid])


def test_the_note_shows_until_an_owner_dismisses_it(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login_as(client, *OWNER)
        state = app.state.services.state
        doc = store.load(state)
        record = _maintenance(doc, notices=[store.NOTICE_NO_CLEANUPS])
        store.save(state, doc)
        listed = next(i for i in client.get(f"{API}/automations").json()["items"] if i["id"] == record["id"])
        assert listed["notices"] == [store.NOTICE_NO_CLEANUPS]
        dismissed = client.post(f"{API}/automations/{record['id']}/notices/dismiss", headers=CSRF)
        assert dismissed.status_code == 200
        assert next(i for i in dismissed.json()["items"] if i["id"] == record["id"])["notices"] == []


def test_an_owners_edit_clears_the_note(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login_as(client, *OWNER)
        state = app.state.services.state
        doc = store.load(state)
        record = _maintenance(doc, notices=[store.NOTICE_NO_CLEANUPS], enabled=False)
        store.save(state, doc)
        body = {key: record[key] for key in ("name", "description", "enabled", "trigger", "mode", "backup_first", "stop_on_error", "steps")}
        saved = client.put(f"{API}/automations/{record['id']}", json=body, headers=CSRF)
        assert saved.status_code == 200, saved.text
        assert next(i for i in saved.json()["items"] if i["id"] == record["id"])["notices"] == []


# ── Schedules shorter than 5 minutes ───────────────────────────────────────


def test_a_plain_schedule_under_five_minutes_is_slowed_and_stays_on(tmp_path: Path):
    """2026.11.4's schedules page allowed any interval; adopting one used to switch it off."""
    from tests.test_heal_w1_automations import _schedule

    state, registry, _rid = _from_2026_11_4(tmp_path, approved=False)
    _schedule(state, "every-minute", "health-check", {}, seconds=60)
    state.create_schedule(
        schedule_id="off-and-fast", name="off-and-fast", task_id="health-check", schedule_kind="interval",
        schedule_data={"seconds": 60, "start_at": START}, options={}, enabled=False, validation_error=None,
    )
    scheduler = FakeScheduler(state)
    store.migrate(state, scheduler, registry)

    items = {r["name"]: r for r in store.load(state)["items"].values()}
    fast = items["every-minute"]
    assert fast["enabled"] is True
    assert fast["trigger"]["seconds"] == 300
    assert fast["notices"] == [store.NOTICE_SLOWED]
    assert items["off-and-fast"]["enabled"] is False  # left as it was: switching it on asks for 5 minutes
    assert "notices" not in items["off-and-fast"]
    made = [p for p in scheduler.created if p.name == "every-minute"]
    assert made and made[-1].schedule_data["seconds"] == 300

    again = FakeScheduler(state)
    store.migrate(state, again, registry)
    assert {r["name"]: r for r in store.load(state)["items"].values()}["every-minute"] == fast
    assert not [p for p in again.created if p.name == "every-minute"]


def test_new_saves_under_five_minutes_are_still_refused(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login_as(client, *OWNER)
        body = {"name": "Too fast", "enabled": True, "trigger": {"type": "interval", "seconds": 60, "start_at": START},
                "mode": "preview", "steps": [{"task_id": "health-check", "options": {}}]}
        for path, payload in (
            ("automations", body),
            ("schedules", {"name": "Too fast", "task_id": "health-check", "kind": "interval", "seconds": 60, "start_at": START}),
        ):
            refused = client.post(f"{API}/{path}", json=payload, headers=CSRF)
            assert refused.status_code == 422
            assert "every 5 minutes" in refused.text
        # Switched off it couldn't run, but its card would still read "Every minute" (#241).
        off = {**body, "enabled": False}
        refused = client.post(f"{API}/automations", json=off, headers=CSRF)
        assert refused.status_code == 422 and "every 5 minutes" in refused.text
        made = client.post(f"{API}/automations", json={**off, "trigger": {**off["trigger"], "seconds": 300}}, headers=CSRF)
        assert made.status_code == 201
        made_id = next(i["id"] for i in made.json()["items"] if i["name"] == "Too fast")
        refused = client.put(f"{API}/automations/{made_id}", json=off, headers=CSRF)
        assert refused.status_code == 422 and "every 5 minutes" in refused.text


# ── Schedules with no start time ───────────────────────────────────────────


def test_a_plain_schedule_with_no_start_keeps_its_rhythm_and_stays_on(tmp_path: Path):
    """2026.11.4's schedules page made start times optional; adopting one used to switch it off."""
    state, registry, _rid = _from_2026_11_4(tmp_path, approved=False)
    state.create_schedule(
        schedule_id="hourly", name="hourly", task_id="health-check", schedule_kind="interval",
        schedule_data={"seconds": 3600, "run_if_missed": False}, options={}, enabled=True, validation_error=None,
    )
    made_at = state.get_schedule("hourly")["created_at"]
    scheduler = FakeScheduler(state)
    store.migrate(state, scheduler, registry)

    hourly = next(r for r in store.load(state)["items"].values() if r["name"] == "hourly")
    assert hourly["enabled"] is True
    assert hourly["trigger"]["start_at"] == made_at  # counted from when it was made, as before
    assert [p.schedule_data["start_at"] for p in scheduler.created if p.name == "hourly"] == [made_at]

    again = FakeScheduler(state)
    store.migrate(state, again, registry)
    assert next(r for r in store.load(state)["items"].values() if r["name"] == "hourly") == hourly
    assert not [p for p in again.created if p.name == "hourly"]


def test_one_that_ran_counts_from_its_last_run(tmp_path: Path):
    state, registry, _rid = _from_2026_11_4(tmp_path, approved=False)
    state.create_schedule(
        schedule_id="hourly", name="hourly", task_id="health-check", schedule_kind="interval",
        schedule_data={"seconds": 3600}, options={}, enabled=True, validation_error=None,
    )
    with sqlite3.connect(tmp_path / "state.db") as conn:
        conn.execute("UPDATE schedules SET last_enqueued_at = ? WHERE schedule_id = 'hourly'", ("2026-11-28T10:15:00Z",))
    store.migrate(state, FakeScheduler(state), registry)
    hourly = next(r for r in store.load(state)["items"].values() if r["name"] == "hourly")
    assert (hourly["enabled"], hourly["trigger"]["start_at"]) == (True, "2026-11-28T10:15:00Z")


def test_a_new_automation_with_no_start_is_still_refused(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login_as(client, *OWNER)
        body = {"name": "No start", "enabled": True, "trigger": {"type": "interval", "seconds": 3600},
                "mode": "preview", "steps": [{"task_id": "health-check", "options": {}}]}
        refused = client.post(f"{API}/automations", json=body, headers=CSRF)
        assert refused.status_code == 422
        assert "Choose when" in refused.text


# ── An interval the builder doesn't offer, saved back unchanged ─────────────


def test_an_unchanged_interval_the_builder_doesnt_offer_is_accepted_back(tmp_path: Path, monkeypatch):
    """The builder sends a 5- or 90-minute trigger back as it was when only the name changes."""
    app = make_app(tmp_path, monkeypatch)[0]
    with TestClient(app) as client:
        login_as(client, *OWNER)
        state = app.state.services.state
        for seconds in (300, 5400):
            trigger = {"type": "interval", "seconds": seconds, "start_at": "2026-11-28T09:00:00Z"}
            made = client.post(f"{API}/automations", headers=CSRF, json={
                "name": f"Every {seconds}", "enabled": True, "trigger": trigger, "mode": "preview",
                "steps": [{"task_id": "health-check", "options": {}}],
            })
            assert made.status_code == 201, made.text
            record = next(i for i in made.json()["items"] if i["name"] == f"Every {seconds}")
            body = {key: record[key] for key in ("description", "enabled", "trigger", "mode", "backup_first", "stop_on_error", "steps")}
            saved = client.put(f"{API}/automations/{record['id']}", json={**body, "name": "Renamed"}, headers=CSRF)
            assert saved.status_code == 200, saved.text
            after = next(i for i in saved.json()["items"] if i["id"] == record["id"])
            assert after["enabled"] is True
            assert {k: after["trigger"][k] for k in trigger} == trigger
            assert state.get_schedule(after["schedule_id"])["schedule_data"]["seconds"] == seconds
