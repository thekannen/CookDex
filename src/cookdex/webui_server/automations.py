"""Automations: named workflows of jobs, run on a trigger.

An automation is an ordered list of steps (a job and its options), settings
that apply to the whole run (preview or apply, back up first, stop when a step
fails) and a trigger (run by hand, every so often, or once). Enabled
automations with a time-based trigger own one schedule, which starts the
hidden ``workflow`` task (see cookdex.workflow_runner).

CookDex ships a few standard automations, switched off. On first start,
schedules made before automations existed are converted into automations,
keeping their timing and options. Approval carries over only when the
automation does exactly what the schedule did.

An approval is kept for the automation's exact steps and settings (see
tasks.workflow_digest), so changing what it does needs approval again.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any

from datetime import datetime
from zoneinfo import ZoneInfo

from .scheduler import MIN_INTERVAL_SECONDS, SchedulePayload, parse_calendar, server_timezone
from .state import StateStore, utc_now_iso
from .tasks import WORKFLOW_TASK, TaskRegistry, policy_key
from ..workflow_runner import step_options

DOCUMENT_KEY = "automations_v2"
LEGACY_DOCUMENT_KEY = "automations"
# Set once the one-time approval carry-over for backup-only automations ran.
BACKUP_APPROVALS_FLAG = "backup_approvals_carried"
# Set once the approvals the first two 2026.12.1 betas withdrew were given back.
REPAIR_APPROVALS_FLAG = "repair_approvals_restored"
# Notes CookDex leaves on an automation it changed itself. The Automations
# page shows them until an owner dismisses them or edits the automation.
NOTICE_NO_CLEANUPS = "no_cleanups"
NOTICE_SLOWED = "slowed"
DAY = 86_400
WEEK = 7 * DAY
# Options the automation sets for every step. apply_cleanups stays with the
# step: it says whether an applying step also deletes, renames and merges.
AUTOMATION_KEYS = ("dry_run", "backup_first")
ADOPTED = "Made from a schedule."
# Held while the automations document is read, changed and saved, with the
# schedules that go with it, so two saves can't each make a schedule.
LOCK = threading.RLock()

BUILTINS: list[dict[str, Any]] = [
    {
        "builtin": "nightly-backup",
        "name": "Back up Mealie every night",
        "description": "Makes a Mealie backup and keeps the newest 7 that CookDex made, so there's always a recent restore point. Backups you make yourself are never deleted.",
        "trigger": {"type": "calendar", "every": "day", "time": "03:00"},
        "mode": "apply",
        "backup_first": False,
        "steps": [{"task_id": "mealie-backup", "options": {"keep": 7}}],
    },
    {
        "builtin": "weekly-check",
        "name": "Check the library every week",
        "description": "Scores the library and looks for pages that aren't recipes, duplicates, messy names and duplicate tags. It only looks; you review what it finds in the Library.",
        "trigger": {"type": "calendar", "every": "week", "time": "08:00", "weekday": 0},
        "mode": "preview",
        "steps": [
            {"task_id": "health-check", "options": {}},
            {"task_id": "clean-recipes", "options": {}},
            {"task_id": "cleanup-duplicates", "options": {"target": "taxonomy"}},
        ],
    },
    {
        "builtin": "weekly-organize",
        "name": "Organize new recipes every week",
        "description": "Links ingredients, adds tags and categories with your rules, and fills in servings. Starts as a preview, so you can see what it would do before letting it apply.",
        "trigger": {"type": "calendar", "every": "week", "time": "09:00", "weekday": 0},
        "mode": "preview",
        "steps": [
            {"task_id": "ingredient-parse", "options": {}},
            {"task_id": "tag-categorize", "options": {"method": "rules"}},
            {"task_id": "yield-normalize", "options": {}},
        ],
    },
    {
        "builtin": "weekly-discover",
        "name": "Import new recipes every week",
        "description": "Imports new recipes from the sources switched on in Discover, up to the number you choose.",
        "trigger": {"type": "calendar", "every": "week", "time": "08:00", "weekday": 0},
        "mode": "apply",
        "backup_first": False,
        "steps": [{"task_id": "recipe-dredger", "options": {"max_total": 25}}],
    },
]


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def new_record(template: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    now = utc_now_iso()
    record = {
        "id": _new_id(),
        "name": template["name"],
        "description": template.get("description", ""),
        "builtin": template.get("builtin"),
        "enabled": False,
        "trigger": dict(template.get("trigger") or {"type": "manual"}),
        "mode": template.get("mode", "preview"),
        "backup_first": template.get("backup_first", True),
        "stop_on_error": template.get("stop_on_error", True),
        "steps": [dict(step) for step in template.get("steps", [])],
        "schedule_id": None,
        "created_at": now,
        "updated_at": now,
    }
    record.update(overrides)
    return record


def load(state: StateStore) -> dict[str, Any]:
    value = state.get_document(DOCUMENT_KEY)
    if isinstance(value, dict) and isinstance(value.get("items"), dict):
        return value
    return {"items": {}, "order": []}


def save(state: StateStore, doc: dict[str, Any]) -> None:
    state.set_document(DOCUMENT_KEY, doc)


def workflow_options(record: dict[str, Any], *, mode: str | None = None) -> dict[str, Any]:
    """Options for the hidden workflow task that runs *record*."""
    return {
        "workflow": {
            "id": record["id"],
            "name": record["name"],
            "mode": mode or record.get("mode", "preview"),
            "backup_first": bool(record.get("backup_first", True)),
            "stop_on_error": bool(record.get("stop_on_error", True)),
            "steps": record.get("steps") or [],
        }
    }


def writes(registry: TaskRegistry, record: dict[str, Any]) -> bool:
    return registry.build_execution(WORKFLOW_TASK, workflow_options(record)).dangerous_requested


def is_approved(state: StateStore, record: dict[str, Any], policies: dict[str, Any] | None = None) -> bool:
    """Whether *record*, as it is now, is approved. Pass *policies* to read them once for many records."""
    key = policy_key(WORKFLOW_TASK, workflow_options(record))
    policies = state.list_task_policies() if policies is None else policies
    return bool(policies.get(key, {}).get("allow_dangerous"))


def _legacy_key(record: dict[str, Any]) -> str:
    """Where earlier releases kept an automation's approval: by its id alone."""
    return f"workflow:{record['id']}"


def _approval_keys(state: StateStore, record: dict[str, Any]) -> list[str]:
    """Every approval kept for *record*: older versions of it, and the id-only key of earlier releases."""
    legacy = _legacy_key(record)
    return [
        key
        for key, policy in state.list_task_policies().items()
        if policy.get("allow_dangerous") and (key == legacy or key.startswith(legacy + ":"))
    ]


def set_approved(state: StateStore, record: dict[str, Any], approved: bool) -> None:
    """Approve *record* as it is now, or withdraw it. One approval per automation."""
    for key in _approval_keys(state, record):
        state.set_task_policy(key, False)
    if approved:
        state.set_task_policy(policy_key(WORKFLOW_TASK, workflow_options(record)), True)


def add_notice(record: dict[str, Any], code: str) -> None:
    notices = record.setdefault("notices", [])
    if code not in notices:
        notices.append(code)


def clear_notices(record: dict[str, Any]) -> None:
    """An owner has seen or changed the automation: CookDex's notes about it go."""
    record["notices"] = []


def schedule_definition(trigger: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """(kind, data) for a time-based trigger, or None for manual ones."""
    kind = str(trigger.get("type") or "manual")
    if kind == "interval":
        seconds = int(trigger.get("seconds") or 0)
        start_at = str(trigger.get("start_at") or "").strip()
        if seconds < MIN_INTERVAL_SECONDS:
            raise ValueError("Run at most every 5 minutes.")
        if not start_at:
            raise ValueError("Choose when this automation should run.")
        return "interval", {"seconds": seconds, "start_at": start_at, "run_if_missed": True}
    if kind == "once":
        run_at = str(trigger.get("run_at") or "").strip()
        if not run_at:
            raise ValueError("Choose when this automation should run.")
        return "once", {"run_at": run_at, "run_if_missed": True}
    if kind == "calendar":
        data = {
            "every": trigger.get("every"),
            "time": trigger.get("time"),
            "weekday": int(trigger.get("weekday") or 0),
            "timezone": trigger.get("timezone") or server_timezone(),
            "run_if_missed": True,
        }
        parse_calendar(data)
        return "calendar", data
    return None


def to_calendar(trigger: dict[str, Any], zone_name: str) -> dict[str, Any] | None:
    """A daily or weekly interval trigger as a calendar one at the same local time.

    Fixed intervals are anchored in UTC, so they drift by an hour across a
    daylight-saving change; calendar triggers keep the wall-clock time.
    """
    if trigger.get("type") != "interval" or int(trigger.get("seconds") or 0) not in (DAY, WEEK):
        return None
    start = trigger.get("start_at")
    zone = ZoneInfo(zone_name)
    if start:
        local = datetime.fromisoformat(str(start).replace("Z", "+00:00")).astimezone(zone)
        time_text, weekday = f"{local.hour:02d}:{local.minute:02d}", (local.weekday() + 1) % 7
    else:
        time_text, weekday = str(trigger.get("time") or "03:00"), int(trigger.get("weekday") or 0)
    return {
        "type": "calendar",
        "every": "day" if int(trigger["seconds"]) == DAY else "week",
        "time": time_text,
        "weekday": weekday,
        "timezone": zone_name,
    }


def sync_schedule(scheduler, record: dict[str, Any]) -> None:
    """Make the automation's schedule match it: one while on and timed, none otherwise."""
    old = record.get("schedule_id")
    if old:
        scheduler.delete_schedule(old)
    record["schedule_id"] = None
    if not record.get("enabled"):
        return
    definition = schedule_definition(record.get("trigger") or {})
    if definition is None:
        return
    kind, data = definition
    created = scheduler.create_schedule(
        SchedulePayload(
            name=record["name"],
            task_id=WORKFLOW_TASK,
            schedule_kind=kind,
            schedule_data=data,
            options=workflow_options(record),
            enabled=True,
        )
    )
    record["schedule_id"] = created["schedule_id"]


def _sync_kept_on(scheduler, record: dict[str, Any]) -> None:
    """sync_schedule for an automation CookDex changes itself, at startup.

    One that is on and runs more often than every 5 minutes (allowed by
    earlier releases' plain schedules) is slowed to that and stays on, with
    a note saying so. One with no start time counts from when it was made
    (or now), as the scheduler would have. One that still doesn't validate
    is switched off. Saves still refuse both.
    """
    trigger = record.get("trigger") or {}
    interval = record.get("enabled") and trigger.get("type") == "interval"
    seconds = int(trigger.get("seconds") or 0) if interval else 0
    if 0 < seconds < MIN_INTERVAL_SECONDS:
        trigger = record["trigger"] = {**trigger, "seconds": MIN_INTERVAL_SECONDS}
        add_notice(record, NOTICE_SLOWED)
    if interval and not str(trigger.get("start_at") or "").strip():
        record["trigger"] = {**trigger, "start_at": record.get("created_at") or utc_now_iso()}
    try:
        sync_schedule(scheduler, record)
    except ValueError:
        record["enabled"] = False


def _steps_from_options(registry: TaskRegistry, task_id: str, options: dict[str, Any]) -> list[dict[str, Any]]:
    kept = {k: v for k, v in (options or {}).items() if k not in AUTOMATION_KEYS}
    if registry.get(task_id).has_option("apply_cleanups"):
        # Unset meant "don't" for the schedule; in an automation it means "do".
        kept.setdefault("apply_cleanups", False)
    return [{"task_id": task_id, "options": kept}]


def _trigger_from_schedule(schedule: dict[str, Any]) -> dict[str, Any]:
    data = schedule.get("schedule_data") or {}
    if schedule.get("schedule_kind") == "once":
        return {"type": "once", "run_at": data.get("run_at")}
    # A plain schedule may have no start time: the scheduler counts it from
    # its last run, or when it was made (SchedulerService._anchored). The
    # automation keeps that rhythm.
    start_at = data.get("start_at") or schedule.get("last_enqueued_at") or schedule.get("created_at")
    return {"type": "interval", "seconds": int(data.get("seconds") or DAY), "start_at": start_at}


def migrate(state: StateStore, scheduler, registry: TaskRegistry) -> dict[str, int] | None:
    """Create the standard automations and convert older schedules, once.

    Later versions may add standard automations; those are added (switched
    off) on the next start.
    """
    with LOCK:
        return _migrate(state, scheduler, registry)


def _migrate(state: StateStore, scheduler, registry: TaskRegistry) -> dict[str, int] | None:
    existing = state.get_document(DOCUMENT_KEY)
    if isinstance(existing, dict) and isinstance(existing.get("items"), dict):
        # Once per install: documents from earlier releases may hold automations made wrongly.
        first_start = not existing.get("adopted_repaired")
        if first_start:
            _repair_adopted(state, scheduler, existing)
            existing["adopted_repaired"] = True
        # Its own flag: the first two betas withdrew what the repair now keeps.
        approvals_restored = not existing.get(REPAIR_APPROVALS_FLAG)
        if approvals_restored:
            _restore_repair_approvals(state, existing)
            existing[REPAIR_APPROVALS_FLAG] = True
        _upgrade_approvals(state, existing)
        # Its own flag: installs on the first 2026.12.1 beta had already
        # done the repair above when this was added.
        backups_carried = not existing.get(BACKUP_APPROVALS_FLAG)
        if backups_carried:
            _carry_backup_approvals(state, registry, existing)
            existing[BACKUP_APPROVALS_FLAG] = True
        have = {record.get("builtin") for record in existing["items"].values()}
        added = [template for template in BUILTINS if template["builtin"] not in have]
        for template in added:
            record = new_record(template)
            existing["items"][record["id"]] = record
            existing["order"].append(record["id"])
        adopted = adopt_schedules(state, scheduler, registry, existing)
        converted = _calendar_triggers(scheduler, existing)
        if first_start or approvals_restored or backups_carried or added or adopted or converted:
            save(state, existing)
        _drop_orphan_schedules(state, scheduler, existing)
        return None

    # Made with this release's rules, so it has nothing to repair.
    doc: dict[str, Any] = {
        "items": {}, "order": [], "adopted_repaired": True, REPAIR_APPROVALS_FLAG: True, BACKUP_APPROVALS_FLAG: True
    }
    legacy = state.get_document(LEGACY_DOCUMENT_KEY)
    legacy = legacy if isinstance(legacy, dict) else {}
    policies = state.list_task_policies()
    schedules = {s["schedule_id"]: s for s in state.list_schedules()}

    for template in BUILTINS:
        old = legacy.get(template["builtin"]) or {}
        record = new_record(template)
        owned = [sid for sid in old.get("schedule_ids") or [] if sid in schedules]
        if old.get("enabled") and owned:
            first = schedules[owned[0]]
            record["enabled"] = True
            record["trigger"] = {
                **_trigger_from_schedule(first),
                "time": old.get("time") or template["trigger"].get("time"),
                "weekday": old.get("weekday", template["trigger"].get("weekday")),
            }
            if template["builtin"] == "weekly-discover" and old.get("max_total"):
                record["steps"] = [{"task_id": "recipe-dredger", "options": {"max_total": int(old["max_total"])}}]
            if all(policies.get(step["task_id"], {}).get("allow_dangerous") for step in record["steps"]):
                set_approved(state, record, True)
        for sid in owned:
            schedules.pop(sid, None)
            scheduler.delete_schedule(sid)
        doc["items"][record["id"]] = record
        doc["order"].append(record["id"])

    converted = adopt_schedules(state, scheduler, registry, doc, schedules=list(schedules.values()), sync=False)

    for record in doc["items"].values():
        _sync_kept_on(scheduler, record)
    _carry_backup_approvals(state, registry, doc)
    save(state, doc)
    _drop_orphan_schedules(state, scheduler, doc)
    return {"converted": converted}


def _carry_backup_approvals(state: StateStore, registry: TaskRegistry, doc: dict[str, Any]) -> None:
    """Approve enabled automations whose only approval-gated steps leave the library alone.

    Until 2026.12.1 a backup without a number to keep didn't need approval,
    so an automation or schedule that only backed up never got one. Since a
    backup counts as a change, such an automation is skipped at every run
    without it. Nothing that changes recipes, tags or other library data is
    approved here; an owner still approves those. Safe to run again: an
    approved record is left as it is.
    """
    from ..workflow_runner import plan

    policies = state.list_task_policies()
    for record in doc["items"].values():
        if not record.get("enabled") or record.get("mode") != "apply" or is_approved(state, record, policies):
            continue
        try:
            steps = plan(workflow_options(record)["workflow"], registry)
        except (ValueError, KeyError):
            continue
        gated = [step for step in steps if step["execution"].dangerous_requested]
        if gated and not any(step["changes_library"] for step in gated):
            set_approved(state, record, True)


def _drop_orphan_schedules(state: StateStore, scheduler, doc: dict[str, Any]) -> None:
    """Delete automation schedules no automation owns (left by an interrupted or racing save)."""
    owned = {record.get("schedule_id") for record in doc["items"].values()}
    for schedule in state.list_schedules():
        if schedule.get("task_id") == WORKFLOW_TASK and schedule["schedule_id"] not in owned:
            scheduler.delete_schedule(schedule["schedule_id"])


def _upgrade_approvals(state: StateStore, doc: dict[str, Any]) -> None:
    """Move approvals kept by automation id alone (earlier releases) to the automation as stored."""
    policies = state.list_task_policies()
    for record in doc["items"].values():
        if policies.get(_legacy_key(record), {}).get("allow_dangerous"):
            set_approved(state, record, True)


def _repair_adopted(state: StateStore, scheduler, doc: dict[str, Any]) -> None:
    """Fix automations that earlier releases made from schedules wrongly.

    Those releases dropped a maintenance step's apply_cleanups, so the
    automation deleted, renamed and merged although the schedule didn't, and
    made plain backup schedules previews, which now skip the backup. What the
    schedule said is gone, so a maintenance step gets the setting that never
    deletes. That does less than what has been running, so an approval it
    had is kept (for the changed steps), and a note says what CookDex did.
    """
    policies = state.list_task_policies()
    for record in doc["items"].values():
        if record.get("description") != ADOPTED or len(record.get("steps") or []) != 1:
            continue
        step = record["steps"][0]
        options = step.get("options") or {}
        if step.get("task_id") == "data-maintenance" and record.get("mode") == "apply" and "apply_cleanups" not in options:
            was_approved = is_approved(state, record, policies) or bool(
                policies.get(_legacy_key(record), {}).get("allow_dangerous")
            )
            step["options"] = {**options, "apply_cleanups": False}
            # The approval key is the steps' digest, so approve after the change.
            set_approved(state, record, was_approved)
            add_notice(record, NOTICE_NO_CLEANUPS)
        elif step.get("task_id") == "mealie-backup" and record.get("mode") == "preview":
            record["mode"] = "apply"
            if policies.get("mealie-backup", {}).get("allow_dangerous"):
                set_approved(state, record, True)
        else:
            continue
        _sync_kept_on(scheduler, record)


def _when(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _restore_repair_approvals(state: StateStore, doc: dict[str, Any]) -> None:
    """Give back the approvals the 2026.12.1-beta.1 and beta.2 repair withdrew.

    Those betas withdrew the approval of each maintenance automation the
    repair above changed. The repair wrote no record of that, so an approval
    is given back only when the database shows it was the repair, and that
    no owner has acted since:

    - the automation is on, shaped as the repair left it, and has no
      approval row for what it does now (approved or withdrawn);
    - the approval it had before (by id, as 2026.11.4 kept it, or for the
      steps before the repair) is withdrawn, at the moment its schedule was
      remade (the repair remade it in the same step);
    - the automation hasn't been saved since. The repair didn't save it, so
      its saved time is from before that start; an equal stamp (a coarse
      clock) still counts as before, since nothing saves an automation in
      the same step as the repair, and an owner's save that withdraws an
      approval writes the row for what it does now, checked first.

    Automations that were off then have no schedule to tell by, so they are
    left for an owner, who is asked to approve one when switching it on.
    """
    policies = state.list_task_policies()
    for record in doc["items"].values():
        if not (record.get("enabled") and _repaired_maintenance(record)):
            continue
        if policy_key(WORKFLOW_TASK, workflow_options(record)) in policies:
            continue
        schedule = state.get_schedule(str(record.get("schedule_id") or ""))
        remade, saved = _when((schedule or {}).get("created_at")), _when(record.get("updated_at"))
        if remade is None or saved is None:
            continue
        step = record["steps"][0]
        before = {**record, "steps": [{**step, "options": {k: v for k, v in step["options"].items() if k != "apply_cleanups"}}]}
        for key in (_legacy_key(record), policy_key(WORKFLOW_TASK, workflow_options(before))):
            row = policies.get(key) or {}
            withdrawn = _when(row.get("updated_at"))
            if row.get("allow_dangerous") is False and withdrawn and saved <= withdrawn and abs((remade - withdrawn).total_seconds()) <= 60:
                set_approved(state, record, True)
                add_notice(record, NOTICE_NO_CLEANUPS)
                break


def _repaired_maintenance(record: dict[str, Any]) -> bool:
    """Whether *record* is shaped as the repair leaves an adopted maintenance automation."""
    steps = record.get("steps") or []
    return (
        record.get("description") == ADOPTED
        and record.get("mode") == "apply"
        and len(steps) == 1
        and steps[0].get("task_id") == "data-maintenance"
        and (steps[0].get("options") or {}).get("apply_cleanups") is False
    )


def adopt_schedules(
    state: StateStore,
    scheduler,
    registry: TaskRegistry,
    doc: dict[str, Any],
    *,
    schedules: list[dict[str, Any]] | None = None,
    sync: bool = True,
) -> int:
    """Turn plain job schedules into one-step automations, so there's one list.

    Covers schedules made before automations existed and ones made later in
    the classic tools view. Timing and options carry over. The job's approval
    carries over only when the automation runs exactly what the schedule ran.
    """
    policies = state.list_task_policies()
    converted = 0
    for schedule in schedules if schedules is not None else state.list_schedules():
        task_id = str(schedule.get("task_id") or "")
        if task_id == WORKFLOW_TASK or task_id not in registry.task_ids:
            continue
        options = dict(schedule.get("options") or {})
        try:
            before = registry.build_execution(task_id, options)
        except (ValueError, KeyError):
            before = None  # the automation shows the problem
        applies = bool(before and before.dangerous_requested)
        steps = _steps_from_options(registry, task_id, options)
        record = new_record(
            {"name": str(schedule.get("name") or registry.get(task_id).title)},
            enabled=bool(schedule.get("enabled")),
            trigger=to_calendar(_trigger_from_schedule(schedule), server_timezone()) or _trigger_from_schedule(schedule),
            mode="apply" if applies else "preview",
            backup_first=bool(options.get("backup_first", True)),
            steps=steps,
            description=ADOPTED,
        )
        if applies and policies.get(task_id, {}).get("allow_dangerous") and _same_run(registry, before, steps[0]):
            set_approved(state, record, True)
        scheduler.delete_schedule(schedule["schedule_id"])
        if sync:
            _sync_kept_on(scheduler, record)
        doc["items"][record["id"]] = record
        doc["order"].append(record["id"])
        converted += 1
    return converted


def _same_run(registry: TaskRegistry, before, step: dict[str, Any]) -> bool:
    """Whether *step*, applied in an automation, runs the same command as the schedule did."""
    task_id = step["task_id"]
    after = registry.build_execution(task_id, step_options(registry.get(task_id), step["options"], apply=True))
    return (after.command, after.env) == (before.command, before.env)


def _calendar_triggers(scheduler, doc: dict[str, Any]) -> int:
    """Turn daily and weekly interval triggers into calendar ones, in the server's zone."""
    zone_name = server_timezone()
    changed = 0
    for record in doc["items"].values():
        trigger = to_calendar(record.get("trigger") or {}, zone_name)
        if trigger is None:
            continue
        record["trigger"] = trigger
        _sync_kept_on(scheduler, record)
        changed += 1
    return changed
