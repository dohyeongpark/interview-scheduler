"""/api/chat, /api/chat/stream (SPEC §6.4).

POST /api/chat
  - application/json: {session_id?, message, notice_text?}
  - multipart/form-data: message, session_id?, notice_text?, files[] (≤ 4, 스크린샷·.txt·.eml)
    첨부는 그래프 밖에서 build_notice_input() 으로 글자만 뽑아 notice_text 로 넘긴다 → 이미지가 체크포인트에 남지 않음
    AttachmentError → code.http_status (413·415·422·502) + 안내 문구
DELETE /api/chat/{session_id}  204 — 대화 삭제: 서버에 남은 대화 맥락(체크포인트)과 실행 기록을 지운다. 저장한 면접·계획은 그대로
GET /api/chat/stream?session_id&message — SSE. 실행 이벤트(step)를 흘리고 마지막에 answer(위 응답과 같은 구조)

턴이 끝나면 대화 맥락의 면접을 DB 에 DRAFT 로 저장하고 id 를 맥락에 되돌려 넣는다 (계획 저장·면접 확인 API 가 씀)
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from app.agents.notice_input import Attachment, AttachmentError, build_notice_input
from app.api.errors import ApiProblem
from app.events import Event, EventType, new_session_id
from app.repositories import interviews as iv_repo
from app.repositories.logs import delete_session_logs

router = APIRouter(prefix="/api/chat", tags=["chat"])

MAX_MESSAGE = 4000


class ChatRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE)
    notice_text: str | None = Field(default=None, max_length=20000)


class ChatResponse(BaseModel):
    session_id: str
    run_id: str
    answer: str
    kind: str | None = Field(description="응답 종류: plan · unsatisfied · ask · blocked · notice · change · mails · ...")
    response: dict[str, Any] | None = Field(description="화면용 구조 (respond 노드)")
    route_options: list[dict[str, Any]] = Field(description="동선 안 요약 (저장용 상세 제외)")
    excluded: list[dict[str, Any]]
    steps: list[dict[str, Any]] = Field(description="노드 순서와 걸린 시간")
    replan_points: list[dict[str, Any]]
    interview_id: int | None = Field(description="대화 맥락의 면접 DB id (DRAFT 또는 CONFIRMED)")
    notice_input: dict[str, Any] | None = Field(description="첨부 요약 {sources[], chars, warnings[]} — 본문 없음")


# ---- 입력 ----

async def read_request(request: Request) -> tuple[ChatRequest, list[Attachment]]:
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data"):
        form = await request.form()
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        atts = [Attachment(filename=f.filename or "", data=await f.read(), content_type=f.content_type or "")
                for f in files]
        try:
            req = ChatRequest(session_id=form.get("session_id") or None, message=str(form.get("message") or ""),
                              notice_text=form.get("notice_text") or None)
        except ValueError:
            raise ApiProblem(422, "INVALID_INPUT", "message 가 비었거나 너무 깁니다.")
        return req, atts
    try:
        body = await request.json()
        return ChatRequest.model_validate(body), []
    except (ValueError, json.JSONDecodeError):
        raise ApiProblem(422, "INVALID_INPUT", "요청 형식이 올바르지 않습니다. {session_id?, message} JSON 을 보내 주세요.")


def notice_from(req: ChatRequest, atts: list[Attachment], settings: Any) -> tuple[str | None, dict[str, Any] | None]:
    if not atts:
        return req.notice_text, None
    try:
        ni = build_notice_input(req.notice_text, atts, settings=settings)
    except AttachmentError as e:
        raise ApiProblem(e.code.http_status, e.code.value, e.message, filename=e.filename)
    return ni.notice_text, ni.summary()


# ---- 실행 ----

class Collector:
    """한 세션의 이번 턴 이벤트만 모은다 (버스는 앱 전체가 공유)."""

    def __init__(self, bus: Any, session_id: str, on_event: Any = None) -> None:
        self.session_id, self.events, self.on_event = session_id, [], on_event
        self._off = bus.subscribe(self._take)

    def _take(self, e: Event) -> None:
        if e.session_id == self.session_id:
            self.events.append(e)
            if self.on_event:
                self.on_event(e)

    def close(self) -> None:
        self._off()


def sync_interview(agent: Any, session_id: str, state: dict[str, Any]) -> int | None:
    """맥락의 면접을 DB 에 DRAFT 로 저장(이미 있으면 갱신)하고 id 를 맥락에 넣는다."""
    iv = state.get("interview")
    if not iv or not (iv.get("start_at") or iv.get("company") or iv.get("address")):
        return iv.get("id") if iv else None
    if "interview_past" in (state.get("missing") or []):
        return None   # 지난 일정은 저장하지 않는다 (되물은 뒤 고친 날짜로 저장) [결정 2026-11-19]
    meta = state.get("notice_meta") or {}
    iid = iv_repo.upsert_draft(session_id, iv, iv.get("id"), source="MAIL" if meta.get("message_id") else "PASTE",
                               db_path=agent.settings.db_path)
    if iv.get("id") != iid:
        agent.graph.update_state({"configurable": {"thread_id": session_id}}, {"interview": {**iv, "id": iid}})
    return iid


def to_response(res: Any, events: list[Event], interview_id: int | None, notice_input: dict[str, Any] | None
                ) -> ChatResponse:
    st = res.state
    return ChatResponse(
        session_id=res.session_id, run_id=res.run_id, answer=res.answer,
        kind=(st.get("response") or {}).get("kind"), response=st.get("response"),
        route_options=[{k: v for k, v in o.items() if k != "detail"} for o in st.get("route_options") or []],
        excluded=st.get("excluded") or [],
        steps=[{"node": e.node, "duration_ms": e.payload.get("duration_ms")} for e in events
               if e.type is EventType.NODE_END],
        replan_points=[e.payload for e in events if e.type is EventType.REPLAN],
        interview_id=interview_id, notice_input=notice_input,
    )


def run_chat(agent: Any, req: ChatRequest, notice_text: str | None, notice_input: dict[str, Any] | None,
             on_event: Any = None) -> ChatResponse:
    session_id = req.session_id or new_session_id()
    col = Collector(agent.bus, session_id, on_event)
    try:
        res = agent.turn(session_id, req.message, notice_text)
    finally:
        col.close()
    iid = sync_interview(agent, session_id, res.state)
    return to_response(res, col.events, iid, notice_input)


@router.post("", response_model=ChatResponse, summary="한 턴 실행 (JSON 또는 multipart 첨부)",
             openapi_extra={"requestBody": {"content": {
                 "application/json": {"schema": ChatRequest.model_json_schema()},
                 "multipart/form-data": {"schema": {"type": "object", "required": ["message"], "properties": {
                     "message": {"type": "string"}, "session_id": {"type": "string"}, "notice_text": {"type": "string"},
                     "files": {"type": "array", "items": {"type": "string", "format": "binary"}, "maxItems": 4}}}}}}})
async def chat(request: Request) -> ChatResponse:
    agent = request.app.state.agent
    req, atts = await read_request(request)
    notice_text, ni = await run_in_threadpool(notice_from, req, atts, agent.settings)
    return await run_in_threadpool(run_chat, agent, req, notice_text, ni)


# ---- SSE ----

def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


STREAM_TYPES = {EventType.NODE_START, EventType.NODE_END, EventType.TOOL_CALL, EventType.TOOL_RESULT, EventType.REPLAN,
                EventType.ERROR}


@router.delete("/{session_id}", status_code=204, summary="대화 삭제 (맥락·실행 기록)")
def delete_chat(session_id: str, request: Request) -> Response:
    """기록이 없어도 204 — 브라우저에만 남은 대화도 지울 수 있어야 한다. 면접·계획은 지우지 않는다."""
    agent = request.app.state.agent
    delete_session_logs(session_id, agent.settings.db_path)
    saver = getattr(agent.graph, "checkpointer", None)
    if saver is not None and hasattr(saver, "delete_thread"):
        saver.delete_thread(session_id)
    return Response(status_code=204)


@router.get("/stream", summary="한 턴 실행 (SSE: step 이벤트 → answer)")
async def chat_stream(request: Request, message: str = Query(min_length=1, max_length=MAX_MESSAGE),
                      session_id: str | None = Query(default=None, max_length=64)) -> StreamingResponse:
    agent = request.app.state.agent
    req = ChatRequest(session_id=session_id or new_session_id(), message=message)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def on_event(e: Event) -> None:
        if e.type in STREAM_TYPES:
            loop.call_soon_threadsafe(queue.put_nowait, ("step", {"type": e.type.value, "node": e.node, "seq": e.seq,
                                                                   **_step_payload(e)}))

    def work() -> None:
        try:
            out = run_chat(agent, req, None, None, on_event)
            loop.call_soon_threadsafe(queue.put_nowait, ("answer", out.model_dump(mode="json")))
        except Exception:  # noqa: BLE001 — 스트림에는 코드·안내만
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"code": "INTERNAL_ERROR",
                                                                   "message": "답변을 만들지 못했습니다."}))

    threading.Thread(target=work, daemon=True).start()

    async def gen():
        yield _sse("session", {"session_id": req.session_id})
        while True:
            kind, data = await queue.get()
            yield _sse(kind, data)
            if kind in ("answer", "error"):
                break

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def _step_payload(e: Event) -> dict[str, Any]:
    """SSE 에 싣는 값 — Tool 인자는 빼고 이름·결과만 (화면 진행 표시용)."""
    p = e.payload
    if e.type is EventType.TOOL_CALL:
        return {"tool": p.get("tool"), "task_id": p.get("task_id")}
    if e.type is EventType.TOOL_RESULT:
        return {k: p.get(k) for k in ("tool", "task_id", "ok", "error_code", "cached", "duration_ms")}
    if e.type is EventType.REPLAN:
        return {"count": p.get("count"), "strategy": p.get("strategy")}
    if e.type is EventType.ERROR:
        return {"code": p.get("code")}
    return {"duration_ms": p.get("duration_ms")} if e.type is EventType.NODE_END else {}
