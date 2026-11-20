"""/api/interviews (SPEC §2.6, §6.4, FR-16).

GET   /api/interviews[?session_id]     목록
GET   /api/interviews/{id}             상세 (원문 인용 source_quotes 포함)
PATCH /api/interviews/{id}
  - 값 고치기·확인: {필드..., confirm?, session_id?}
      DRAFT 는 그대로 반영, CONFIRMED 를 고치면 변경 이력 + 일시·장소 변경 시 연결 계획 needs_review
  - 변경 안내 반영: {session_id, apply_change: true}
      그 세션 마지막 답변의 change_proposal 을 반영 (SPEC §2.6 ② 사용자 확인 후 갱신)
  → {interview, affected_plans[], warnings[], replan_suggested}
  session_id 를 주면 대화 맥락의 면접도 DB 값으로 맞춘다 (다음 턴 동선 계산이 바뀐 값을 씀)
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agents.timeutil import iso
from app.api.errors import ApiProblem
from app.api.plans import sync_plan_calendar
from app.repositories import interviews as iv_repo

router = APIRouter(prefix="/api/interviews", tags=["interviews"])

CONTEXT_KEYS = ("id", "status", "company", "start_at", "end_at", "location_name", "address", "lat", "lng",
                "dress_code", "items_to_bring", "notes", "source_quotes")


class InterviewPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: str | None = Field(default=None, max_length=100)
    start_at: datetime | None = None
    end_at: datetime | None = None
    location_name: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=200)
    dress_code: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)
    confirm: bool = False
    session_id: str | None = Field(default=None, max_length=64)
    apply_change: bool = Field(default=False, description="세션 마지막 답변의 변경 안내 제안을 반영")


class InterviewOut(BaseModel):
    interview: dict[str, Any]
    affected_plans: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    replan_suggested: bool = False


def _db(request: Request) -> Any:
    return request.app.state.agent.settings.db_path


def _config(session_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": session_id}}


def _sync_context(agent: Any, session_id: str | None, interview: dict[str, Any], **extra: Any) -> None:
    if not session_id:
        return
    snap = agent.graph.get_state(_config(session_id))
    current = (snap.values if snap else {}).get("interview") or {}
    if current.get("id") not in (None, interview["id"]):
        return   # 그 세션은 다른 면접을 보고 있음 — 건드리지 않는다
    merged = {**current, **{k: interview.get(k) for k in CONTEXT_KEYS}}
    agent.graph.update_state(_config(session_id), {"interview": merged, **extra})


@router.get("", summary="면접 목록")
def list_interviews(request: Request, session_id: str | None = Query(default=None, max_length=64)
                    ) -> list[dict[str, Any]]:
    return iv_repo.list_interviews(session_id, _db(request))


@router.get("/{interview_id}", summary="면접 상세")
def get_interview(interview_id: int, request: Request) -> dict[str, Any]:
    iv = iv_repo.get_interview(interview_id, _db(request))
    if iv is None:
        raise ApiProblem(404, "NOT_FOUND", "면접을 찾지 못했습니다.")
    return iv


def _sync_linked_calendars(interview_id: int, settings: Any, db: Any) -> None:
    """면접 일시·장소·회사명이 바뀌면 캘린더에 동기화된 연결 계획의 일정도 새 값으로 맞춘다 (SPEC §2.6)."""
    for p in iv_repo.plans_for_interview(interview_id, db):
        if p.get("calendar_event_ids"):
            sync_plan_calendar(p["id"], settings)


@router.patch("/{interview_id}", response_model=InterviewOut, summary="면접 수정·확인, 변경 안내 반영")
def patch_interview(interview_id: int, body: InterviewPatch, request: Request) -> InterviewOut:
    agent = request.app.state.agent
    db = _db(request)
    if iv_repo.get_interview(interview_id, db) is None:
        raise ApiProblem(404, "NOT_FOUND", "면접을 찾지 못했습니다.")

    if body.apply_change:
        if not body.session_id:
            raise ApiProblem(422, "INVALID_INPUT", "변경 안내를 반영하려면 session_id 가 필요합니다.")
        snap = agent.graph.get_state(_config(body.session_id))
        proposal = (snap.values if snap else {}).get("change_proposal") or {}
        if proposal.get("interview_id") != interview_id or not proposal.get("changes"):
            raise ApiProblem(404, "PROPOSAL_NOT_FOUND", "이 세션의 마지막 답변에 이 면접의 변경 안내가 없습니다.")
        out = iv_repo.apply_interview_change(interview_id, proposal["changes"], "CHANGE_NOTICE", db)
        if body.confirm:
            out = {**out, "interview": iv_repo.update_interview(interview_id, {}, confirm=True, db_path=db)["interview"]}
        _sync_linked_calendars(interview_id, agent.settings, db)
        _sync_context(agent, body.session_id, out["interview"], change_proposal=None)
        return InterviewOut(**out, replan_suggested=bool(out["affected_plans"]))

    fields = body.model_dump(exclude_unset=True, exclude={"confirm", "session_id", "apply_change"})
    fields = {k: iso(v) if isinstance(v, datetime) else v for k, v in fields.items()}
    if not fields and not body.confirm:
        raise ApiProblem(422, "INVALID_INPUT", "바꿀 항목이 없습니다.")
    start, end = fields.get("start_at"), fields.get("end_at")
    cur = iv_repo.get_interview(interview_id, db) or {}
    start, end = start or cur.get("start_at"), end if "end_at" in fields else cur.get("end_at")
    if start and end and datetime.fromisoformat(end) <= datetime.fromisoformat(start):
        raise ApiProblem(422, "INVALID_TIME", "면접 종료 시각이 시작 시각보다 빠르거나 같습니다.")
    try:
        out = iv_repo.update_interview(interview_id, fields, confirm=body.confirm, db_path=db)
    except ValueError as e:
        raise ApiProblem(422, "INVALID_INPUT", str(e))
    if fields:
        _sync_linked_calendars(interview_id, agent.settings, db)
    _sync_context(agent, body.session_id, out["interview"])
    return InterviewOut(**out, replan_suggested=bool(out["affected_plans"]))
