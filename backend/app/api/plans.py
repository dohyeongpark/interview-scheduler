"""/api/plans (SPEC §6.4, FR-15).

POST   /api/plans            {session_id, interview_id, route_option_id} → {plan, overlaps[], warnings[]}
       동선 안은 그 세션의 마지막 답변(대화 상태 route_options)에서 찾는다. 겹침이 있어도 저장한다 (목록만 돌려줌)
GET    /api/plans            목록 (날짜순, 겹침 표시)
GET    /api/plans/{id}       상세 + 겹침 + 경고
PATCH  /api/plans/{id}       시각·예매 상태·숙소 정보 → {plan, warnings[]} (여유 시간 위반, 체크인 날짜 불일치)
DELETE /api/plans/{id}       204
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.agents.judge_overlap import find_overlapping_events, window_of_plan
from app.agents.plan_checks import PlanEditError, plan_warnings, save_warnings
from app.api.errors import ApiProblem
from app.config import TZ
from app.repositories import interviews as iv_repo
from app.repositories import plans as plan_repo
from app.repositories.settings import get_user_settings
from app.schemas.plan import TravelPlan
from app.tools.schedule import (AGENT_AUTHOR, INTERVIEW_CATEGORY, delete_conflicting_events,
                                get_store, register_plan_to_calendar, remove_plan_from_calendar)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/plans", tags=["plans"])

Status = Literal["NOT_BOOKED", "BOOKED"]
SYNC_FIELDS = {"outbound_depart_at", "outbound_arrive_at", "return_depart_at", "return_arrive_at",
               "outbound_status", "return_status"}


class PlanCreate(BaseModel):
    session_id: str = Field(max_length=64)
    interview_id: int
    route_option_id: str = Field(max_length=200, description="채팅 응답 route_options[].option_id")


class PlanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outbound_depart_at: datetime | None = None
    outbound_arrive_at: datetime | None = None
    return_depart_at: datetime | None = None
    return_arrive_at: datetime | None = None
    outbound_status: Status | None = None
    return_status: Status | None = None
    lodging_status: Literal["NOT_BOOKED", "ENTERED", "VERIFIED"] | None = None
    lodging_name: str | None = Field(default=None, max_length=100)
    lodging_address: str | None = Field(default=None, max_length=200)
    check_in_date: date | None = None


class PlanOut(BaseModel):
    plan: TravelPlan
    overlaps: list[dict[str, Any]] = Field(default_factory=list)
    schedule_conflicts: list[dict[str, Any]] = Field(default_factory=list, description="기존 일정(캘린더)과 겹치는 구간 — 조정 필요")
    day_events: list[dict[str, Any]] = Field(default_factory=list, description="해당 날짜의 기존 일정 (캘린더 타임라인 표시용)")
    warnings: list[str] = Field(default_factory=list)
    calendar_sync: dict[str, Any] | None = Field(default=None, description="캘린더 동기화 결과 (저장·수정·수동 동기화 시)")


def _db(request: Request) -> Any:
    return request.app.state.agent.settings.db_path


def _buffer(db: Any) -> int | None:
    return (get_user_settings(db) or {}).get("arrival_buffer_min")


def _get(plan_id: int, db: Any) -> TravelPlan:
    plan = plan_repo.get_plan(plan_id, db)
    if plan is None:
        raise ApiProblem(404, "NOT_FOUND", "계획을 찾지 못했습니다.")
    return plan


def schedule_data(plan: TravelPlan, settings: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """계획의 이동 구간과 겹치는 기존 일정 + 해당 날짜 전체 기존 일정 (캘린더). 실패는 빈 목록."""
    w = window_of_plan(plan)
    if w is None:
        return [], []
    day_start = datetime.combine(w.start_at.date(), time.min, tzinfo=TZ)
    day_end = datetime.combine(w.end_at.date() + timedelta(days=1), time.min, tzinfo=TZ)
    try:
        events = get_store(settings).list_events(min(day_start, w.start_at), max(day_end, w.end_at + timedelta(minutes=1)))
    except Exception:  # noqa: BLE001 — 인증 만료·네트워크·저장소 오류 모두 (알림은 선택 기능)
        log.warning("계획 %s 의 기존 일정을 확인하지 못함", plan.id, exc_info=True)
        return [], []
    l1 = [e.l1() for e in events]
    conflicts = [c.view() for c in find_overlapping_events(w, l1)]
    day = [{"title": ev["title"], "start_at": ev["start_at"], "end_at": ev["end_at"]}
           for ev in l1 if not ev.get("all_day") and not ev.get("created_by_agent")]
    return conflicts, day


def sync_plan_calendar(plan_id: int, settings: Any, *, raise_on_error: bool = False) -> dict[str, Any]:
    """계획의 면접·이동·예매 알림 일정을 캘린더에 동기화한다. 실패해도 기본 흐름은 깨지 않는다."""
    res = register_plan_to_calendar(plan_id, settings=settings)
    if res.ok and res.data:
        return {
            "synced": True, "backend": res.meta.basis,
            "category": res.data.get("category", INTERVIEW_CATEGORY),
            "author": res.data.get("author", AGENT_AUTHOR),
            "dedicated_calendar": bool(res.data.get("dedicated_calendar")),
            "created": len(res.data.get("created") or []), "updated": len(res.data.get("updated") or []),
            "deleted": len(res.data.get("deleted") or []), "kept": len(res.data.get("kept") or []),
            "event_ids": res.data.get("event_ids") or {}, "warnings": res.data.get("warnings") or [],
        }
    err = res.error
    code = err.code.value if err else "CALENDAR_ERROR"
    msg = err.message if err else "캘린더 동기화에 실패했습니다."
    if raise_on_error:
        status = 404 if code == "NOT_FOUND" else 422 if code == "INVALID_INPUT" else 503
        raise ApiProblem(status, code, msg)
    log.warning("계획 %s 캘린더 동기화 실패: %s", plan_id, code)
    return {"synced": False, "error_code": code, "error_message": msg, "warnings": []}


def unsync_plan_calendar(plan_id: int, settings: Any, *, raise_on_error: bool = False) -> dict[str, Any]:
    """에이전트가 캘린더에 만든 그 계획의 일정을 모두 삭제한다."""
    res = remove_plan_from_calendar(plan_id, settings=settings)
    if res.ok and res.data:
        return {"synced": False, "backend": res.meta.basis, "deleted": len(res.data.get("deleted") or [])}
    err = res.error
    code = err.code.value if err else "CALENDAR_ERROR"
    msg = err.message if err else "캘린더 일정을 지우지 못했습니다."
    if raise_on_error:
        raise ApiProblem(503, code, msg)
    log.warning("계획 %s 캘린더 정리 실패: %s", plan_id, code)
    return {"synced": False, "error_code": code, "error_message": msg}


def _out(plan: TravelPlan, db: Any, warnings: list[str] | None = None, settings: Any = None,
         calendar_sync: dict[str, Any] | None = None) -> PlanOut:
    """settings 를 주면 기존 일정과의 겹침도 확인한다 (저장·상세·수정에서만 — 목록은 캘린더를 부르지 않음)."""
    if warnings is None:
        try:
            warnings = plan_warnings(plan, _buffer(db))
        except PlanEditError as e:
            warnings = [str(e)]
    conflicts, day = schedule_data(plan, settings) if settings is not None else ([], [])
    return PlanOut(plan=plan, overlaps=[o.view() for o in plan_repo.overlaps_for(plan, db)], warnings=warnings,
                   schedule_conflicts=conflicts, day_events=day, calendar_sync=calendar_sync)


@router.post("", response_model=PlanOut, status_code=201, summary="채팅에서 고른 동선 안을 계획으로 저장")
def create_plan(body: PlanCreate, request: Request) -> PlanOut:
    agent = request.app.state.agent
    db = _db(request)
    interview = iv_repo.get_interview(body.interview_id, db)
    if interview is None:
        raise ApiProblem(404, "NOT_FOUND", "면접을 찾지 못했습니다.")
    snap = agent.graph.get_state({"configurable": {"thread_id": body.session_id}})
    state = snap.values if snap else {}
    option = next((o for o in state.get("route_options") or [] if o.get("option_id") == body.route_option_id), None)
    if option is None:
        raise ApiProblem(404, "OPTION_NOT_FOUND", "이 세션의 마지막 답변에 그 동선 안이 없습니다. 동선을 다시 찾아 주세요.")
    ctx_iv = state.get("interview") or {}
    if ctx_iv.get("id") is not None and ctx_iv["id"] != body.interview_id:
        raise ApiProblem(409, "INTERVIEW_MISMATCH", "이 동선 안은 다른 면접을 기준으로 계산되었습니다.")
    try:
        pid = plan_repo.create_plan_from_option(body.interview_id, option, db)
    except ValueError as e:
        raise ApiProblem(422, "INVALID_INPUT", str(e))
    sync = sync_plan_calendar(pid, agent.settings)
    plan = _get(pid, db)
    out = _out(plan, db, [], agent.settings, calendar_sync=sync)
    out.warnings = save_warnings(plan, interview) + [o["message"] for o in out.overlaps]
    agent.graph.update_state({"configurable": {"thread_id": body.session_id}},
                             {"selected_option_id": body.route_option_id})
    return out


@router.get("", response_model=list[PlanOut], summary="계획 목록")
def list_plans(request: Request) -> list[PlanOut]:
    db = _db(request)
    return [_out(p, db) for p in plan_repo.list_plans(db)]


@router.get("/{plan_id}", response_model=PlanOut, summary="계획 상세")
def get_plan(plan_id: int, request: Request) -> PlanOut:
    db = _db(request)
    return _out(_get(plan_id, db), db, settings=request.app.state.agent.settings)


@router.patch("/{plan_id}", response_model=PlanOut, summary="시각·예매 상태·숙소 정보 수정")
def patch_plan(plan_id: int, body: PlanPatch, request: Request) -> PlanOut:
    db = _db(request)
    settings = request.app.state.agent.settings
    current = _get(plan_id, db)
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise ApiProblem(422, "INVALID_INPUT", "바꿀 항목이 없습니다.")
    preview = current.model_copy(update=fields)
    try:
        plan_warnings(preview, _buffer(db))             # 저장 전에 거부할 수정인지 확인
    except PlanEditError as e:
        raise ApiProblem(422, "INVALID_TIME", str(e))
    plan = plan_repo.update_plan(plan_id, fields, db)
    sync = None
    if current.calendar_event_ids or (SYNC_FIELDS & fields.keys()):
        sync = sync_plan_calendar(plan_id, settings)
        plan = _get(plan_id, db)
    return _out(plan, db, settings=settings, calendar_sync=sync)


@router.post("/{plan_id}/calendar", response_model=PlanOut, summary="계획의 면접·이동·예매 알림 일정을 캘린더에 동기화")
def sync_calendar(plan_id: int, request: Request) -> PlanOut:
    db = _db(request)
    settings = request.app.state.agent.settings
    _get(plan_id, db)
    sync = sync_plan_calendar(plan_id, settings, raise_on_error=True)
    return _out(_get(plan_id, db), db, settings=settings, calendar_sync=sync)


@router.post("/{plan_id}/replace-conflicts", response_model=PlanOut, summary="겹치는 기존 개인 일정을 삭제하고 새 면접·이동 일정을 동기화")
def replace_conflicts(plan_id: int, request: Request) -> PlanOut:
    db = _db(request)
    settings = request.app.state.agent.settings
    _get(plan_id, db)
    del_res = delete_conflicting_events(plan_id, settings=settings)
    if not del_res.ok:
        err = del_res.error
        raise ApiProblem(503, err.code.value if err else "CALENDAR_ERROR",
                         err.message if err else "기존 일정을 삭제하지 못했습니다.")
    sync = sync_plan_calendar(plan_id, settings, raise_on_error=True)
    sync["deleted_conflicts"] = list((del_res.data or {}).get("deleted") or [])
    return _out(_get(plan_id, db), db, settings=settings, calendar_sync=sync)


@router.delete("/{plan_id}/calendar", response_model=PlanOut, summary="에이전트가 캘린더에 등록한 이 계획의 일정 제거")
def unsync_calendar(plan_id: int, request: Request) -> PlanOut:
    db = _db(request)
    settings = request.app.state.agent.settings
    _get(plan_id, db)
    sync = unsync_plan_calendar(plan_id, settings, raise_on_error=True)
    return _out(_get(plan_id, db), db, settings=settings, calendar_sync=sync)


@router.delete("/{plan_id}", status_code=204, summary="계획 삭제")
def delete_plan(plan_id: int, request: Request) -> Response:
    db = _db(request)
    settings = request.app.state.agent.settings
    current = plan_repo.get_plan(plan_id, db)
    if current is None:
        raise ApiProblem(404, "NOT_FOUND", "계획을 찾지 못했습니다.")
    if current.calendar_event_ids:
        unsync_plan_calendar(plan_id, settings)
    plan_repo.delete_plan(plan_id, db)
    return Response(status_code=204)
