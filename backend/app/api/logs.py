"""/api/logs (SPEC §6.4, FR-14). 실행 로그는 조회·세션 삭제만 — 수정 API 는 두지 않는다 (DB 트리거도 UPDATE 를 막음).

GET    /api/logs                       세션 목록 (최근 순) {session_id, started_at, last_at, runs, events, errors, replans}
GET    /api/logs/{session_id}[?run_id] 발생 순서대로 이벤트
DELETE /api/logs/{session_id}          204 (없으면 404)
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from app.api.errors import ApiProblem
from app.repositories.logs import delete_session_logs, list_session_logs, list_sessions

router = APIRouter(prefix="/api/logs", tags=["logs"])


class SessionSummary(BaseModel):
    session_id: str
    started_at: str
    last_at: str
    runs: int
    events: int
    errors: int
    replans: int


class LogEvent(BaseModel):
    session_id: str
    run_id: str
    seq: int
    ts: str
    type: str
    node: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class SessionLogs(BaseModel):
    session_id: str
    runs: list[str] = Field(description="발생 순서대로 run_id")
    events: list[LogEvent]


def _db(request: Request) -> Any:
    return request.app.state.agent.settings.db_path


@router.get("", response_model=list[SessionSummary], summary="세션 목록")
def sessions(request: Request) -> list[dict[str, Any]]:
    return list_sessions(_db(request))


@router.get("/{session_id}", response_model=SessionLogs, summary="세션의 이벤트 (발생 순서)")
def session_logs(session_id: str, request: Request,
                 run_id: str | None = Query(default=None, max_length=64)) -> SessionLogs:
    events = list_session_logs(session_id, run_id, _db(request))
    if not events:
        raise ApiProblem(404, "NOT_FOUND", "이 세션의 실행 기록이 없습니다.")
    return SessionLogs(session_id=session_id, runs=list(dict.fromkeys(e["run_id"] for e in events)),
                       events=[LogEvent(**e) for e in events])


@router.delete("/{session_id}", status_code=204, summary="세션 실행 기록 삭제")
def delete_logs(session_id: str, request: Request) -> Response:
    if delete_session_logs(session_id, _db(request)) == 0:
        raise ApiProblem(404, "NOT_FOUND", "이 세션의 실행 기록이 없습니다.")
    return Response(status_code=204)
