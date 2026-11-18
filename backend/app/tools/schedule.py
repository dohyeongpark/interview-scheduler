"""캘린더 (확장 FR-23) — 일정 저장소 + L1 list_schedule.

ScheduleStore 인터페이스에 구현체 두 개를 둔다. 입출력 형식은 같다.
- LocalScheduleStore : SQLite schedule_events (기본, SCHEDULE_BACKEND=local)
- GoogleCalendarStore: Google Calendar primary (SCHEDULE_BACKEND=google)

정책
- 에이전트가 만든 일정에는 표시를 남긴다. Google 은 extendedProperties.private.agent=interview-scheduler
- 에이전트가 만든 일정만 수정·삭제한다. 사용자 일정을 건드리려 하면 NOT_FOUND
- 시각은 모두 Asia/Seoul. 종일 일정은 그날 00:00 ~ 다음 날 00:00(끝 제외)

Agent 연결(레지스트리 등록, judge 충돌 반영)은 아직 하지 않는다 (PLAN §1, §5).
"""
from __future__ import annotations

import uuid
from datetime import date as Date
from datetime import datetime, time, timedelta
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from app.config import TZ, ScheduleBackend, Settings, ToolMode, get_settings
from app.db import connect, now_iso
from app.integrations.google_auth import execute, load_credentials
from app.schemas.tool import ErrorCode, ToolResult
from app.tools.base import ApiError, safe_tool

AGENT_KEY, AGENT_VALUE = "agent", "interview-scheduler"
MAX_RANGE_DAYS = 62
EventKind = Literal["booking_reminder", "outbound", "return"]


# ---- 모델 ----

def to_kst(value: datetime | str) -> datetime:
    """ISO 문자열·datetime → Asia/Seoul. 시간대가 없으면 Asia/Seoul 로 본다."""
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def iso(dt: datetime) -> str:
    return to_kst(dt).isoformat(timespec="seconds")


class ScheduleEvent(BaseModel):
    id: str
    title: str
    start_at: datetime
    end_at: datetime
    all_day: bool = False
    created_by_agent: bool = False
    kind: str | None = None
    plan_id: int | None = None

    def l1(self) -> dict[str, Any]:
        """L1 출력 형식 (SPEC §4.4)."""
        return {"title": self.title, "start_at": iso(self.start_at), "end_at": iso(self.end_at),
                "all_day": self.all_day, "created_by_agent": self.created_by_agent}


class NewAgentEvent(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    start_at: datetime
    end_at: datetime
    kind: EventKind
    plan_id: int
    description: str | None = None
    reminder_minutes: int | None = Field(default=None, ge=0, le=40320)  # 팝업 알림 (일정 시작 N분 전)

    @model_validator(mode="after")
    def _order(self) -> "NewAgentEvent":
        self.start_at, self.end_at = to_kst(self.start_at), to_kst(self.end_at)
        if self.end_at <= self.start_at:
            raise ValueError("end_at 은 start_at 보다 늦어야 합니다")
        return self


class ScheduleStore(Protocol):
    def list_events(self, from_at: datetime, to_at: datetime) -> list[ScheduleEvent]: ...
    def list_agent_events(self, plan_id: int) -> list[ScheduleEvent]: ...
    def create_event(self, event: NewAgentEvent) -> ScheduleEvent: ...
    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime) -> ScheduleEvent: ...
    def delete_event(self, event_id: str) -> None: ...


def _not_agent(event_id: str) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, f"에이전트가 만든 일정 중에 {event_id} 가 없습니다.")


# ---- 로컬 (SQLite) ----

class LocalScheduleStore:
    def __init__(self, settings: Settings):
        self.db_path = settings.db_path

    @staticmethod
    def _row(r) -> ScheduleEvent:
        return ScheduleEvent(id=r["id"], title=r["title"], start_at=r["start_at"], end_at=r["end_at"],
                             all_day=bool(r["all_day"]), created_by_agent=bool(r["created_by_agent"]),
                             kind=r["kind"], plan_id=r["plan_id"])

    def _query(self, sql: str, params: tuple) -> list[ScheduleEvent]:
        conn = connect(self.db_path)
        try:
            return [self._row(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def _get_agent(self, event_id: str) -> ScheduleEvent:
        rows = self._query("SELECT * FROM schedule_events WHERE id = ? AND created_by_agent = 1", (event_id,))
        if not rows:
            raise _not_agent(event_id)
        return rows[0]

    def list_events(self, from_at: datetime, to_at: datetime) -> list[ScheduleEvent]:
        return self._query(
            "SELECT * FROM schedule_events WHERE start_at < ? AND end_at > ? ORDER BY start_at",
            (iso(to_at), iso(from_at)),
        )

    def list_agent_events(self, plan_id: int) -> list[ScheduleEvent]:
        return self._query(
            "SELECT * FROM schedule_events WHERE created_by_agent = 1 AND plan_id = ? ORDER BY start_at", (plan_id,))

    def _insert(self, *, title: str, start_at: datetime, end_at: datetime, all_day: bool, by_agent: bool,
                kind: str | None = None, plan_id: int | None = None, description: str | None = None,
                reminder_minutes: int | None = None) -> ScheduleEvent:
        event_id = f"loc_{uuid.uuid4().hex[:12]}"
        conn = connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO schedule_events (id, title, start_at, end_at, all_day, created_by_agent, kind, plan_id, "
                "description, reminder_minutes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, title, iso(start_at), iso(end_at), int(all_day), int(by_agent), kind, plan_id,
                 description, reminder_minutes, now_iso(), now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
        return ScheduleEvent(id=event_id, title=title, start_at=to_kst(start_at), end_at=to_kst(end_at),
                             all_day=all_day, created_by_agent=by_agent, kind=kind, plan_id=plan_id)

    def create_event(self, event: NewAgentEvent) -> ScheduleEvent:
        return self._insert(title=event.title, start_at=event.start_at, end_at=event.end_at, all_day=False,
                            by_agent=True, kind=event.kind, plan_id=event.plan_id,
                            description=event.description, reminder_minutes=event.reminder_minutes)

    def add_user_event(self, title: str, start_at: datetime | str, end_at: datetime | str | None = None,
                       all_day: bool = False) -> ScheduleEvent:
        """사용자의 기존 일정 흉내 (개발·시연·테스트용). 종일이면 start_at 날짜 하루."""
        start = to_kst(start_at)
        if all_day:
            start = datetime.combine(start.date(), time.min, tzinfo=TZ)
            end = start + timedelta(days=1)
        else:
            end = to_kst(end_at) if end_at else start + timedelta(hours=1)
        return self._insert(title=title, start_at=start, end_at=end, all_day=all_day, by_agent=False)

    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime) -> ScheduleEvent:
        ev = self._get_agent(event_id)
        conn = connect(self.db_path)
        try:
            conn.execute("UPDATE schedule_events SET start_at = ?, end_at = ?, updated_at = ? WHERE id = ?",
                         (iso(start_at), iso(end_at), now_iso(), event_id))
            conn.commit()
        finally:
            conn.close()
        return ev.model_copy(update={"start_at": to_kst(start_at), "end_at": to_kst(end_at)})

    def delete_event(self, event_id: str) -> None:
        self._get_agent(event_id)
        conn = connect(self.db_path)
        try:
            conn.execute("DELETE FROM schedule_events WHERE id = ?", (event_id,))
            conn.commit()
        finally:
            conn.close()


# ---- Google Calendar ----

def from_google(ev: dict) -> ScheduleEvent:
    start, end = ev.get("start", {}), ev.get("end", {})
    priv = ev.get("extendedProperties", {}).get("private", {})
    all_day = "date" in start
    if all_day:
        s_at = datetime.combine(Date.fromisoformat(start["date"]), time.min, tzinfo=TZ)
        e_at = datetime.combine(Date.fromisoformat(end["date"]), time.min, tzinfo=TZ)
    else:
        s_at, e_at = to_kst(start["dateTime"]), to_kst(end["dateTime"])
    plan_id = priv.get("plan_id")
    return ScheduleEvent(
        id=ev["id"], title=ev.get("summary") or "(제목 없음)", start_at=s_at, end_at=e_at, all_day=all_day,
        created_by_agent=priv.get(AGENT_KEY) == AGENT_VALUE, kind=priv.get("kind"),
        plan_id=int(plan_id) if plan_id and str(plan_id).isdigit() else None,
    )


def to_google(event: NewAgentEvent) -> dict:
    body: dict[str, Any] = {
        "summary": event.title,
        "start": {"dateTime": iso(event.start_at), "timeZone": "Asia/Seoul"},
        "end": {"dateTime": iso(event.end_at), "timeZone": "Asia/Seoul"},
        "extendedProperties": {"private": {AGENT_KEY: AGENT_VALUE, "kind": event.kind, "plan_id": str(event.plan_id)}},
    }
    if event.description:
        body["description"] = event.description
    if event.reminder_minutes is not None:
        body["reminders"] = {"useDefault": False,
                             "overrides": [{"method": "popup", "minutes": event.reminder_minutes}]}
    return body


class GoogleCalendarStore:
    CALENDAR = "primary"
    SERVICE = "Google Calendar"

    def __init__(self, settings: Settings, service: Any = None):
        if service is None:
            from googleapiclient.discovery import build

            service = build("calendar", "v3", credentials=load_credentials(settings), cache_discovery=False)
        self._events = service.events()

    def _list(self, **params: Any) -> list[ScheduleEvent]:
        out: list[ScheduleEvent] = []
        token = None
        while True:
            res = execute(self._events.list(calendarId=self.CALENDAR, singleEvents=True, orderBy="startTime",
                                            maxResults=250, pageToken=token, **params), self.SERVICE)
            out.extend(from_google(e) for e in res.get("items", []) if e.get("status") != "cancelled")
            token = res.get("nextPageToken")
            if not token:
                return out

    def _get_agent(self, event_id: str) -> ScheduleEvent:
        try:
            raw = execute(self._events.get(calendarId=self.CALENDAR, eventId=event_id), self.SERVICE)
        except ApiError as e:
            if e.code is ErrorCode.NOT_FOUND:
                raise _not_agent(event_id) from e
            raise
        if raw.get("status") == "cancelled":  # 삭제된 일정도 get 으로 조회될 수 있음
            raise _not_agent(event_id)
        ev = from_google(raw)
        if not ev.created_by_agent:
            raise _not_agent(event_id)
        return ev

    def list_events(self, from_at: datetime, to_at: datetime) -> list[ScheduleEvent]:
        return self._list(timeMin=iso(from_at), timeMax=iso(to_at))

    def list_agent_events(self, plan_id: int) -> list[ScheduleEvent]:
        return self._list(privateExtendedProperty=[f"{AGENT_KEY}={AGENT_VALUE}", f"plan_id={plan_id}"])

    def create_event(self, event: NewAgentEvent) -> ScheduleEvent:
        res = execute(self._events.insert(calendarId=self.CALENDAR, body=to_google(event)), self.SERVICE)
        return from_google(res)

    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime) -> ScheduleEvent:
        self._get_agent(event_id)
        body = {"start": {"dateTime": iso(start_at), "timeZone": "Asia/Seoul"},
                "end": {"dateTime": iso(end_at), "timeZone": "Asia/Seoul"}}
        res = execute(self._events.patch(calendarId=self.CALENDAR, eventId=event_id, body=body), self.SERVICE)
        return from_google(res)

    def delete_event(self, event_id: str) -> None:
        self._get_agent(event_id)
        execute(self._events.delete(calendarId=self.CALENDAR, eventId=event_id), self.SERVICE)


def get_store(settings: Settings | None = None) -> ScheduleStore:
    """replay 모드는 네트워크를 쓰지 않도록 항상 로컬 저장소."""
    s = settings or get_settings()
    if s.schedule_backend is ScheduleBackend.GOOGLE and s.tool_mode is not ToolMode.REPLAY:
        return GoogleCalendarStore(s)
    return LocalScheduleStore(s)


# ---- L1 ----

class ListScheduleInput(BaseModel):
    from_at: datetime = Field(description="조회 시작 시각 (ISO 8601). 시간대가 없으면 Asia/Seoul")
    to_at: datetime = Field(description="조회 끝 시각 (ISO 8601)")

    @model_validator(mode="after")
    def _range(self) -> "ListScheduleInput":
        self.from_at, self.to_at = to_kst(self.from_at), to_kst(self.to_at)
        if self.to_at <= self.from_at:
            raise ValueError("to_at 은 from_at 보다 늦어야 합니다")
        if self.to_at - self.from_at > timedelta(days=MAX_RANGE_DAYS):
            raise ValueError(f"조회 기간은 {MAX_RANGE_DAYS}일 이하여야 합니다")
        return self


@safe_tool
def list_schedule(from_at: datetime | str, to_at: datetime | str, settings: Settings | None = None,
                  store: ScheduleStore | None = None) -> ToolResult:
    """L1. 기간과 겹치는 일정 (반복 일정은 펼쳐서, 종일 일정 포함). 일정이 없으면 빈 목록 (실패 아님)."""
    s = settings or get_settings()
    args = ListScheduleInput(from_at=from_at, to_at=to_at)
    st = store or get_store(s)
    events = st.list_events(args.from_at, args.to_at)
    backend = "Google Calendar" if isinstance(st, GoogleCalendarStore) else "로컬 일정"
    return ToolResult.success({"events": [e.l1() for e in events]},
                              basis=f"{backend} {iso(args.from_at)} ~ {iso(args.to_at)}")
