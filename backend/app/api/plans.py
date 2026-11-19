"""/api/plans (SPEC §6.4, FR-15).

POST   /api/plans            {session_id, interview_id, route_option_id} → {plan, overlaps[], warnings[]}
       동선 안은 그 세션의 마지막 답변(대화 상태 route_options)에서 찾는다. 겹침이 있어도 저장한다 (목록만 돌려줌)
GET    /api/plans            목록 (날짜순, 겹침 표시)
GET    /api/plans/{id}       상세 + 겹침 + 경고
PATCH  /api/plans/{id}       시각·예매 상태·숙소 정보 → {plan, warnings[]} (여유 시간 위반, 체크인 날짜 불일치)
DELETE /api/plans/{id}       204
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.agents.plan_checks import PlanEditError, plan_warnings, save_warnings
from app.api.errors import ApiProblem
from app.repositories import interviews as iv_repo
from app.repositories import plans as plan_repo
from app.repositories.settings import get_user_settings
from app.schemas.plan import TravelPlan

router = APIRouter(prefix="/api/plans", tags=["plans"])

Status = Literal["NOT_BOOKED", "BOOKED"]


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
    warnings: list[str] = Field(default_factory=list)


def _db(request: Request) -> Any:
    return request.app.state.agent.settings.db_path


def _buffer(db: Any) -> int | None:
    return (get_user_settings(db) or {}).get("arrival_buffer_min")


def _get(plan_id: int, db: Any) -> TravelPlan:
    plan = plan_repo.get_plan(plan_id, db)
    if plan is None:
        raise ApiProblem(404, "NOT_FOUND", "계획을 찾지 못했습니다.")
    return plan


def _out(plan: TravelPlan, db: Any, warnings: list[str] | None = None) -> PlanOut:
    if warnings is None:
        try:
            warnings = plan_warnings(plan, _buffer(db))
        except PlanEditError as e:
            warnings = [str(e)]
    return PlanOut(plan=plan, overlaps=[o.view() for o in plan_repo.overlaps_for(plan, db)], warnings=warnings)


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
    plan = _get(pid, db)
    out = _out(plan, db, [])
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
    return _out(_get(plan_id, db), db)


@router.patch("/{plan_id}", response_model=PlanOut, summary="시각·예매 상태·숙소 정보 수정")
def patch_plan(plan_id: int, body: PlanPatch, request: Request) -> PlanOut:
    db = _db(request)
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
    return _out(plan, db)


@router.delete("/{plan_id}", status_code=204, summary="계획 삭제")
def delete_plan(plan_id: int, request: Request) -> Response:
    if not plan_repo.delete_plan(plan_id, _db(request)):
        raise ApiProblem(404, "NOT_FOUND", "계획을 찾지 못했습니다.")
    return Response(status_code=204)
