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

from app.agents.timeutil import iso, to_kst
from app.config import TZ, ScheduleBackend, Settings, ToolMode, get_settings
from app.db import connect, now_iso
from app.integrations.google_auth import execute, load_credentials
from app.schemas.tool import ErrorCode, ToolResult
from app.tools.base import ApiError, safe_tool

AGENT_KEY, AGENT_VALUE = "agent", "interview-scheduler"
INTERVIEW_CATEGORY = "면접"
AGENT_AUTHOR = "면접 일정 에이전트"
INTERVIEW_COLOR_ID = "9"  # Google Calendar Blueberry (Apple Blue 톤)
MAX_RANGE_DAYS = 62
EventKind = Literal["interview", "booking_reminder_outbound", "booking_reminder_return", "outbound", "return"]


# ---- 모델 ----
# to_kst()·iso() 는 app.agents.timeutil 에 있다.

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
    category: str = INTERVIEW_CATEGORY
    author: str = AGENT_AUTHOR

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
    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime, title: str | None = None) -> ScheduleEvent: ...
    def delete_event(self, event_id: str) -> None: ...
    def delete_user_event(self, event_id: str) -> None: ...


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

    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime, title: str | None = None) -> ScheduleEvent:
        ev = self._get_agent(event_id)
        new_title = title or ev.title
        conn = connect(self.db_path)
        try:
            conn.execute("UPDATE schedule_events SET title = ?, start_at = ?, end_at = ?, updated_at = ? WHERE id = ?",
                         (new_title, iso(start_at), iso(end_at), now_iso(), event_id))
            conn.commit()
        finally:
            conn.close()
        return ev.model_copy(update={"title": new_title, "start_at": to_kst(start_at), "end_at": to_kst(end_at)})

    def delete_event(self, event_id: str) -> None:
        self._get_agent(event_id)
        conn = connect(self.db_path)
        try:
            conn.execute("DELETE FROM schedule_events WHERE id = ?", (event_id,))
            conn.commit()
        finally:
            conn.close()

    def delete_user_event(self, event_id: str) -> None:
        """사용자가 명시적으로 요청한 경우에만 기존 개인 일정을 삭제한다."""
        rows = self._query("SELECT * FROM schedule_events WHERE id = ? AND created_by_agent = 0", (event_id,))
        if not rows:
            raise ApiError(ErrorCode.NOT_FOUND, f"삭제할 기존 일정({event_id})이 없습니다.")
        conn = connect(self.db_path)
        try:
            conn.execute("DELETE FROM schedule_events WHERE id = ? AND created_by_agent = 0", (event_id,))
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
    meta_line = f"카테고리: {event.category} · 작성자: {event.author}"
    desc = f"{event.description}\n\n{meta_line}".strip() if event.description else meta_line
    body: dict[str, Any] = {
        "summary": event.title,
        "description": desc,
        "colorId": INTERVIEW_COLOR_ID,
        "source": {"title": event.author, "url": f"http://localhost:8000/#/plans/{event.plan_id}"},
        "start": {"dateTime": iso(event.start_at), "timeZone": "Asia/Seoul"},
        "end": {"dateTime": iso(event.end_at), "timeZone": "Asia/Seoul"},
        "extendedProperties": {"private": {
            AGENT_KEY: AGENT_VALUE, "kind": event.kind, "plan_id": str(event.plan_id),
            "category": event.category, "author": event.author,
        }},
    }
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
        self._service = service
        self._events = service.events()
        self._target_cal_id: str | None = None
        self._dedicated_calendar: bool = False

    def _ensure_category_calendar(self) -> str:
        """'면접' 전용 보조 캘린더를 찾거나 생성한다. 권한이 부족(구 calendar.events 토큰)하면 primary 로 폴백."""
        if self._target_cal_id is not None:
            return self._target_cal_id
        cal_list_fn = getattr(self._service, "calendarList", None)
        cals_fn = getattr(self._service, "calendars", None)
        if not callable(cal_list_fn) or not callable(cals_fn):
            self._target_cal_id, self._dedicated_calendar = self.CALENDAR, False
            return self._target_cal_id
        try:
            token = None
            while True:
                res = execute(cal_list_fn().list(pageToken=token, maxResults=250), self.SERVICE)
                for item in res.get("items", []):
                    if item.get("summary") == INTERVIEW_CATEGORY and not item.get("deleted"):
                        self._target_cal_id, self._dedicated_calendar = item["id"], True
                        return self._target_cal_id
                token = res.get("nextPageToken")
                if not token:
                    break
            created = execute(cals_fn().insert(body={
                "summary": INTERVIEW_CATEGORY,
                "timeZone": "Asia/Seoul",
                "description": f"{AGENT_AUTHOR}가 관리하는 면접·이동 일정",
            }), self.SERVICE)
            self._target_cal_id, self._dedicated_calendar = created["id"], True
            try:
                execute(cal_list_fn().patch(calendarId=self._target_cal_id,
                                            body={"colorId": INTERVIEW_COLOR_ID}), self.SERVICE)
            except ApiError:
                pass
            return self._target_cal_id
        except ApiError as e:
            if e.code is ErrorCode.AUTH_FAILED:
                self._target_cal_id, self._dedicated_calendar = self.CALENDAR, False
                return self._target_cal_id
            raise

    @property
    def target_calendar_label(self) -> str:
        cal_id = self._ensure_category_calendar()
        if self._dedicated_calendar and cal_id != self.CALENDAR:
            return f"Google Calendar ({INTERVIEW_CATEGORY})"
        return f"Google Calendar (기본 · 카테고리: {INTERVIEW_CATEGORY})"

    def _list(self, calendar_id: str | None = None, **params: Any) -> list[ScheduleEvent]:
        cid = calendar_id or self.CALENDAR
        out: list[ScheduleEvent] = []
        token = None
        while True:
            res = execute(self._events.list(calendarId=cid, singleEvents=True, orderBy="startTime",
                                            maxResults=250, pageToken=token, **params), self.SERVICE)
            out.extend(from_google(e) for e in res.get("items", []) if e.get("status") != "cancelled")
            token = res.get("nextPageToken")
            if not token:
                return out

    def _find_agent_cal(self, event_id: str) -> tuple[str, ScheduleEvent]:
        cals = [self._ensure_category_calendar()]
        if self.CALENDAR not in cals:
            cals.append(self.CALENDAR)
        for cid in cals:
            try:
                raw = execute(self._events.get(calendarId=cid, eventId=event_id), self.SERVICE)
            except ApiError as e:
                if e.code is ErrorCode.NOT_FOUND:
                    continue
                raise
            if raw.get("status") == "cancelled":
                continue
            ev = from_google(raw)
            if not ev.created_by_agent:
                raise _not_agent(event_id)
            return cid, ev
        raise _not_agent(event_id)

    def _get_agent(self, event_id: str) -> ScheduleEvent:
        return self._find_agent_cal(event_id)[1]

    def list_events(self, from_at: datetime, to_at: datetime) -> list[ScheduleEvent]:
        return self._list(self.CALENDAR, timeMin=iso(from_at), timeMax=iso(to_at))

    def list_agent_events(self, plan_id: int) -> list[ScheduleEvent]:
        cid = self._ensure_category_calendar()
        prop = [f"{AGENT_KEY}={AGENT_VALUE}", f"plan_id={plan_id}"]
        evs = self._list(cid, privateExtendedProperty=prop)
        if cid != self.CALENDAR:
            seen = {e.id for e in evs}
            for old in self._list(self.CALENDAR, privateExtendedProperty=prop):
                if old.id not in seen:
                    evs.append(old)
        return evs

    def create_event(self, event: NewAgentEvent) -> ScheduleEvent:
        cid = self._ensure_category_calendar()
        res = execute(self._events.insert(calendarId=cid, body=to_google(event)), self.SERVICE)
        return from_google(res)

    def update_event_time(self, event_id: str, start_at: datetime, end_at: datetime, title: str | None = None) -> ScheduleEvent:
        cid, _ = self._find_agent_cal(event_id)
        body: dict[str, Any] = {"start": {"dateTime": iso(start_at), "timeZone": "Asia/Seoul"},
                                "end": {"dateTime": iso(end_at), "timeZone": "Asia/Seoul"}}
        if title:
            body["summary"] = title
        res = execute(self._events.patch(calendarId=cid, eventId=event_id, body=body), self.SERVICE)
        return from_google(res)

    def delete_event(self, event_id: str) -> None:
        cid, _ = self._find_agent_cal(event_id)
        execute(self._events.delete(calendarId=cid, eventId=event_id), self.SERVICE)

    def delete_user_event(self, event_id: str) -> None:
        """사용자가 명시적으로 요청한 경우에만 기본 캘린더의 기존 개인 일정을 삭제한다."""
        raw = execute(self._events.get(calendarId=self.CALENDAR, eventId=event_id), self.SERVICE)
        if raw.get("status") == "cancelled":
            raise ApiError(ErrorCode.NOT_FOUND, f"삭제할 기존 일정({event_id})이 없습니다.")
        ev = from_google(raw)
        if ev.created_by_agent:
            raise ApiError(ErrorCode.NOT_FOUND, f"기존 개인 일정이 아닙니다: {event_id}")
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


# ---- L2 ----
#
# 동기화 방식: 계획에서 "있어야 할 에이전트 일정"을 계산하고, 지금 있는 에이전트 일정과 비교해
# 만들기·시각 고치기·지우기를 한다. 여러 번 불러도 결과가 같다.
#   편 NOT_BOOKED → "교통편 예매하기" 알림 (면접 7일 전 09:00, 지났으면 다음 정시 + 경고)
#   편 BOOKED     → 교통편 일정 (출발~도착), 알림 일정은 지움
#   면접 변경     → 있는 일정의 시각만 새 값으로 (SPEC §2.6)

BOOKING_LEAD_DAYS = 7          # [결정] 면접 최소 7일 전 예매
REMINDER_AT = time(9, 0)       # [가정]
REMINDER_MINUTES = 30          # 알림 일정 길이 [가정]
LEG_LABEL = {"outbound": "가는 편", "return": "귀가편"}


class DesiredEvent(NewAgentEvent):
    past_due: bool = False  # 권장 예매 시점이 지나 '다음 정시'로 잡은 알림


def _next_hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def _legs_text(legs: list | None) -> str:
    parts = []
    for leg in legs or []:
        if isinstance(leg, dict):
            parts.append(" ".join(str(leg[k]) for k in ("mode", "name", "service_no", "from", "to") if leg.get(k)))
        else:
            parts.append(str(leg))
    return " → ".join(p for p in parts if p)


def desired_events(plan: Any, now: datetime) -> tuple[list[DesiredEvent], list[str]]:
    """계획 → 있어야 할 에이전트 일정 목록(면접 본 일정 + 예매 알림/교통편)과 경고. 순수 함수."""
    iv = plan.interview
    if iv.start_at is None:
        raise ApiError(ErrorCode.INVALID_INPUT, "면접 시작 시각이 없어 캘린더 일정을 만들 수 없습니다.")
    interview_at = to_kst(iv.start_at)
    interview_end = to_kst(iv.end_at) if iv.end_at else interview_at + timedelta(hours=1)
    company = iv.company or "면접"
    place = iv.location_name or iv.address or "장소 미정"
    about = f"면접: {company} {interview_at:%Y-%m-%d %H:%M} / {place}"

    due = datetime.combine(interview_at.date() - timedelta(days=BOOKING_LEAD_DAYS), REMINDER_AT, tzinfo=TZ)
    past_due = due <= now
    reminder_start = _next_hour(now) if past_due else due

    out: list[DesiredEvent] = [
        DesiredEvent(
            kind="interview", plan_id=plan.id,
            title=f"[면접] {company}",
            start_at=interview_at, end_at=interview_end,
            reminder_minutes=60,
            description=(f"장소: {place}" + ("" if iv.end_at else "\n(면접 종료 시각 미확인 — 1시간으로 임시 표시)")),
        )
    ]
    warnings: list[str] = []

    legs: dict[str, tuple[Any, Any, Any, Any]] = {
        "outbound": (plan.outbound_status, plan.outbound_depart_at, plan.outbound_arrive_at, plan.outbound_legs),
    }
    # 편도(귀가 구간·시각·요금 모두 없음)가 아닐 때만 귀가편 일정·알림 생성
    has_return = (plan.return_legs is not None or plan.return_depart_at is not None
                  or getattr(plan, "return_cost_krw", None) is not None)
    if has_return:
        legs["return"] = (plan.return_status, plan.return_depart_at, plan.return_arrive_at, plan.return_legs)

    for leg, (status, dep, arr, detail) in legs.items():
        label = LEG_LABEL[leg]
        when = f"{to_kst(dep):%m/%d %H:%M} 출발" if dep else "시각 미정(면접 종료 미확인)"
        if status == "NOT_BOOKED":
            out.append(DesiredEvent(
                kind=f"booking_reminder_{leg}", plan_id=plan.id, past_due=past_due,
                title=f"[교통편 예매] {company} {label}",
                start_at=reminder_start, end_at=reminder_start + timedelta(minutes=REMINDER_MINUTES),
                reminder_minutes=0,
                description=f"{label} {when} 승차권을 예매하세요. {_legs_text(detail)}\n{about}".strip(),
            ))
            if past_due:
                warnings.append(f"{label}: 권장 예매 시점({due:%m/%d})이 지났습니다. 알림을 {reminder_start:%m/%d %H:%M}로 잡았습니다.")
        elif dep and arr:
            out.append(DesiredEvent(
                kind=leg, plan_id=plan.id, title=f"[면접 이동] {company} {label}",
                start_at=dep, end_at=arr,
                description=f"{_legs_text(detail)}\n{about}".strip(),
            ))
        else:
            warnings.append(f"{label}: 예매 완료로 표시됐지만 시각이 없어 교통편 일정을 만들지 않았습니다.")
    return out, warnings


def _brief(ev: ScheduleEvent | DesiredEvent, event_id: str | None = None) -> dict[str, Any]:
    return {"kind": ev.kind, "event_id": event_id or getattr(ev, "id", None), "title": ev.title,
            "start_at": iso(ev.start_at), "end_at": iso(ev.end_at)}


class RegisterPlanInput(BaseModel):
    plan_id: int = Field(ge=1, description="저장된 이동 계획 ID. 제목·시각은 서버가 계획에서 읽는다")


@safe_tool
def register_plan_to_calendar(plan_id: int, settings: Settings | None = None, store: ScheduleStore | None = None,
                              now: datetime | None = None) -> ToolResult:
    """L2. 이동 계획 → 면접 일정·예매 알림·교통편 일정 동기화. 에이전트가 만든 그 계획의 일정만 건드린다."""
    from app.repositories.plans import get_plan, update_plan

    s = settings or get_settings()
    args = RegisterPlanInput(plan_id=plan_id)
    plan = get_plan(args.plan_id, s.db_path)
    if plan is None:
        raise ApiError(ErrorCode.NOT_FOUND, f"이동 계획 {args.plan_id} 이 없습니다.")
    want, warnings = desired_events(plan, to_kst(now or datetime.now(TZ)))

    st = store or get_store(s)
    existing: dict[str, list[ScheduleEvent]] = {}
    for ev in st.list_agent_events(plan.id):
        existing.setdefault(ev.kind or "", []).append(ev)

    result: dict[str, list] = {"created": [], "updated": [], "deleted": [], "kept": []}
    for d in want:
        have = existing.pop(d.kind, [])
        for extra in have[1:]:  # 같은 종류가 여러 개면 하나만 남긴다
            st.delete_event(extra.id)
            result["deleted"].append(_brief(extra))
        if not have:
            created = st.create_event(NewAgentEvent(**d.model_dump(exclude={"past_due"})))
            result["created"].append(_brief(created))
            continue
        cur = have[0]
        same = to_kst(cur.start_at) == d.start_at and to_kst(cur.end_at) == d.end_at and cur.title == d.title
        if same or (d.past_due and d.kind.startswith("booking_reminder") and cur.title == d.title):
            result["kept"].append(_brief(cur))  # 기한 지난 알림은 매번 다음 정시로 밀지 않는다
        else:
            result["updated"].append(_brief(st.update_event_time(cur.id, d.start_at, d.end_at, title=d.title)))
    for leftovers in existing.values():  # 더 이상 필요 없는 일정 (예: 예매 완료된 편의 알림)
        for ev in leftovers:
            st.delete_event(ev.id)
            result["deleted"].append(_brief(ev))

    event_ids = {ev["kind"]: ev["event_id"] for ev in (*result["created"], *result["updated"], *result["kept"])
                 if ev.get("kind") and ev.get("event_id")}
    update_plan(plan.id, {"calendar_event_ids": event_ids or None}, s.db_path)

    if isinstance(st, GoogleCalendarStore):
        backend = st.target_calendar_label
        dedicated = st._dedicated_calendar
    else:
        backend, dedicated = f"로컬 일정 ({INTERVIEW_CATEGORY})", True
    return ToolResult.success({
        "plan_id": plan.id, "event_ids": event_ids, "category": INTERVIEW_CATEGORY, "author": AGENT_AUTHOR,
        "dedicated_calendar": dedicated, **result, "warnings": warnings,
    }, basis=backend)


@safe_tool
def delete_conflicting_events(plan_id: int, settings: Settings | None = None,
                              store: ScheduleStore | None = None) -> ToolResult:
    """사용자가 명시적으로 요청한 경우, 계획의 이동·면접 구간과 겹치는 기존 개인 일정을 캘린더에서 삭제한다 (종일 일정 제외)."""
    from app.agents.judge_overlap import window_of_plan
    from app.agents.timeutil import overlaps
    from app.repositories.plans import get_plan

    s = settings or get_settings()
    args = RegisterPlanInput(plan_id=plan_id)
    plan = get_plan(args.plan_id, s.db_path)
    if plan is None:
        raise ApiError(ErrorCode.NOT_FOUND, f"이동 계획 {args.plan_id} 이 없습니다.")
    w = window_of_plan(plan)
    if w is None:
        return ToolResult.success({"plan_id": plan.id, "deleted": []})

    st = store or get_store(s)
    events = st.list_events(w.start_at, max(w.end_at, w.start_at + timedelta(minutes=1)))
    phases = w.phases()
    deleted: list[dict[str, Any]] = []
    for ev in events:
        if ev.all_day or ev.created_by_agent:
            continue
        matched = next((p for p, ps, pe in phases if overlaps(ev.start_at, ev.end_at, ps, pe)), None)
        if matched is None:
            continue
        st.delete_user_event(ev.id)
        deleted.append({"event_id": ev.id, "title": ev.title, "start_at": iso(ev.start_at),
                        "end_at": iso(ev.end_at), "phase": matched.value})
    backend = "Google Calendar" if isinstance(st, GoogleCalendarStore) else "로컬 일정"
    return ToolResult.success({"plan_id": plan.id, "deleted": deleted}, basis=backend)


@safe_tool
def remove_plan_from_calendar(plan_id: int, settings: Settings | None = None,
                              store: ScheduleStore | None = None) -> ToolResult:
    """L2 해제. 에이전트가 만든 그 계획의 캘린더 일정을 모두 지우고 calendar_event_ids 를 비운다."""
    from app.repositories.plans import get_plan, update_plan

    s = settings or get_settings()
    args = RegisterPlanInput(plan_id=plan_id)
    st = store or get_store(s)
    deleted = []
    for ev in st.list_agent_events(args.plan_id):
        st.delete_event(ev.id)
        deleted.append(_brief(ev))
    if get_plan(args.plan_id, s.db_path) is not None:
        update_plan(args.plan_id, {"calendar_event_ids": None}, s.db_path)
    backend = "Google Calendar" if isinstance(st, GoogleCalendarStore) else "로컬 일정"
    return ToolResult.success({"plan_id": args.plan_id, "deleted": deleted}, basis=backend)
