from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..deps import Services, enforce_safety, refuse_workflow, require_editor_session, require_services, require_task_available
from ..scheduler import SchedulePayload, check_interval
from ..schemas import ScheduleCreateRequest, ScheduleUpdateRequest

router = APIRouter(tags=["schedules"])


def _check_seconds(seconds: int) -> None:
    try:
        check_interval(seconds)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _schedule_payload_from_create(request: ScheduleCreateRequest) -> SchedulePayload:
    kind = request.kind
    run_if_missed = bool(request.run_if_missed)
    if kind == "interval":
        seconds = int(request.seconds or 0)
        _check_seconds(seconds)
        data: dict[str, Any] = {"seconds": seconds, "run_if_missed": run_if_missed}
        if request.start_at:
            data["start_at"] = request.start_at.strip()
        if request.end_at:
            data["end_at"] = request.end_at.strip()
    else:  # once
        run_at = str(request.run_at or "").strip()
        if not run_at:
            raise HTTPException(status_code=422, detail="Once schedules require 'run_at'.")
        data = {"run_at": run_at, "run_if_missed": run_if_missed}
    return SchedulePayload(
        name=request.name.strip(),
        task_id=request.task_id.strip(),
        schedule_kind=kind,
        schedule_data=data,
        options=request.options,
        enabled=bool(request.enabled),
    )


def _schedule_payload_from_update(existing: dict[str, Any], request: ScheduleUpdateRequest) -> SchedulePayload:
    kind = request.kind or str(existing["schedule_kind"])
    existing_data = dict(existing.get("schedule_data") or {})
    run_if_missed = bool(
        request.run_if_missed if request.run_if_missed is not None else existing_data.get("run_if_missed", False)
    )
    if kind == "interval":
        existing_seconds = int(existing_data.get("seconds", 0))
        seconds = request.seconds if request.seconds is not None else existing_seconds
        _check_seconds(int(seconds))
        data: dict[str, Any] = {"seconds": int(seconds), "run_if_missed": run_if_missed}
        start_at = request.start_at if request.start_at is not None else existing_data.get("start_at")
        end_at = request.end_at if request.end_at is not None else existing_data.get("end_at")
        if start_at:
            data["start_at"] = str(start_at).strip()
        if end_at:
            data["end_at"] = str(end_at).strip()
    else:  # once
        existing_run_at = str(existing_data.get("run_at", ""))
        run_at = str(request.run_at if request.run_at is not None else existing_run_at).strip()
        if not run_at:
            raise HTTPException(status_code=422, detail="Once schedules require 'run_at'.")
        data = {"run_at": run_at, "run_if_missed": run_if_missed}
    return SchedulePayload(
        name=(request.name or str(existing["name"])).strip(),
        task_id=(request.task_id or str(existing["task_id"])).strip(),
        schedule_kind=kind,
        schedule_data=data,
        options=request.options if request.options is not None else dict(existing["options"]),
        enabled=bool(request.enabled if request.enabled is not None else existing["enabled"]),
    )


@router.get("/schedules")
def list_schedules(
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    return {"items": services.scheduler.list_schedules()}


@router.post("/schedules", status_code=201)
def create_schedule(
    payload: ScheduleCreateRequest,
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    if payload.task_id.strip() not in services.registry.task_ids:
        raise HTTPException(status_code=404, detail=f"Unknown task '{payload.task_id}'.")
    refuse_workflow(payload.task_id.strip())
    require_task_available(services, payload.task_id.strip())
    enforce_safety(services, payload.task_id.strip(), dict(payload.options))
    schedule_payload = _schedule_payload_from_create(payload)
    try:
        return services.scheduler.create_schedule(schedule_payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.patch("/schedules/{schedule_id}")
def update_schedule(
    schedule_id: str,
    payload: ScheduleUpdateRequest,
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, Any]:
    existing = services.state.get_schedule(schedule_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    refuse_workflow(str(existing["task_id"]))
    schedule_payload = _schedule_payload_from_update(existing, payload)
    if schedule_payload.task_id not in services.registry.task_ids:
        raise HTTPException(status_code=404, detail=f"Unknown task '{schedule_payload.task_id}'.")
    refuse_workflow(schedule_payload.task_id)
    enforce_safety(services, schedule_payload.task_id, dict(schedule_payload.options))
    try:
        updated = services.scheduler.update_schedule(schedule_id, schedule_payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if updated is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    return updated


@router.delete("/schedules/{schedule_id}")
def delete_schedule(
    schedule_id: str,
    _session: dict[str, Any] = Depends(require_editor_session),
    services: Services = Depends(require_services),
) -> dict[str, bool]:
    existing = services.state.get_schedule(schedule_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    # An automation's schedule goes with the automation (switch it off or delete it there).
    refuse_workflow(str(existing["task_id"]))
    if not services.scheduler.delete_schedule(schedule_id):
        raise HTTPException(status_code=404, detail="Schedule not found.")
    return {"ok": True}
