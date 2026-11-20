"""일정 저장소(로컬·Google) + L1 list_schedule.

GoogleCalendarStore 는 Calendar API 를 흉내 낸 가짜 service 로 확인한다 (실제 일정을 건드리지 않음).
두 구현체에 같은 시나리오를 돌려 입출력 형식이 같은지 본다 (FR-23).
"""
from __future__ import annotations

import dataclasses
import itertools
from datetime import datetime

import httplib2
import pytest
from googleapiclient.errors import HttpError

from app.config import ScheduleBackend, ToolMode, get_settings
from app.db import init_db
from app.schemas.tool import ErrorCode
from app.tools import schedule
from app.tools.base import ApiError
from app.tools.schedule import (AGENT_KEY, AGENT_VALUE, GoogleCalendarStore, LocalScheduleStore, NewAgentEvent,
                                from_google, to_kst)

KST = "+09:00"


def t(s: str) -> datetime:
    return datetime.fromisoformat(s + KST)


# ---- 가짜 Google Calendar service ----

class _Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self, num_retries: int = 0):
        return self.fn()


def _http(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": status}), b"{}")


class FakeEvents:
    """events() 리소스 흉내. timeMin/timeMax 겹침, privateExtendedProperty 필터, 페이지 나눔."""

    def __init__(self, page_size: int = 2):
        self.items: dict[str, dict] = {}
        self.page_size = page_size
        self.calls: list[tuple[str, dict]] = []
        self._ids = itertools.count(1)

    def add(self, ev: dict) -> dict:
        ev = {"id": f"g{next(self._ids)}", "status": "confirmed", **ev}
        self.items[ev["id"]] = ev
        return ev

    @staticmethod
    def _bounds(ev: dict) -> tuple[datetime, datetime]:
        e = from_google(ev)
        return e.start_at, e.end_at

    def list(self, **kw):
        self.calls.append(("list", kw))

        def run():
            evs = list(self.items.values())
            if "timeMin" in kw:
                lo, hi = to_kst(kw["timeMin"]), to_kst(kw["timeMax"])
                evs = [e for e in evs if self._bounds(e)[0] < hi and self._bounds(e)[1] > lo]
            for cond in kw.get("privateExtendedProperty") or []:
                k, v = cond.split("=", 1)
                evs = [e for e in evs if e.get("extendedProperties", {}).get("private", {}).get(k) == v]
            evs.sort(key=lambda e: self._bounds(e)[0])
            start = int(kw.get("pageToken") or 0)
            page = evs[start:start + self.page_size]
            res = {"items": page}
            if start + self.page_size < len(evs):
                res["nextPageToken"] = str(start + self.page_size)
            return res
        return _Req(run)

    def get(self, calendarId, eventId):
        self.calls.append(("get", {"eventId": eventId}))

        def run():
            if eventId not in self.items:
                raise _http(404)
            return self.items[eventId]
        return _Req(run)

    def insert(self, calendarId, body):
        self.calls.append(("insert", {"body": body}))
        return _Req(lambda: self.add(body))

    def patch(self, calendarId, eventId, body):
        self.calls.append(("patch", {"eventId": eventId, "body": body}))

        def run():
            self.items[eventId].update(body)
            return self.items[eventId]
        return _Req(run)

    def delete(self, calendarId, eventId):
        self.calls.append(("delete", {"eventId": eventId}))
        return _Req(lambda: self.items.pop(eventId) and None)


class FakeService:
    def __init__(self):
        self.ev = FakeEvents()

    def events(self):
        return self.ev


# ---- 공통 픽스처: 두 구현체에 같은 사용자 일정을 깔아 둔다 ----

@pytest.fixture
def settings(tmp_path):
    return dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, db_path=init_db(tmp_path / "t.db"))


def seed_local(settings) -> LocalScheduleStore:
    st = LocalScheduleStore(settings)
    st.add_user_event("팀 회의", "2026-11-24T15:00:00", "2026-11-24T16:00:00")
    st.add_user_event("가족 행사", "2026-11-25T00:00:00", all_day=True)
    st.add_user_event("지난 일정", "2026-11-20T10:00:00", "2026-11-20T11:00:00")
    return st


def seed_google(settings) -> tuple[GoogleCalendarStore, FakeEvents]:
    svc = FakeService()
    svc.ev.add({"summary": "팀 회의", "start": {"dateTime": "2026-11-24T15:00:00+09:00"},
                "end": {"dateTime": "2026-11-24T16:00:00+09:00"}})
    svc.ev.add({"summary": "가족 행사", "start": {"date": "2026-11-25"}, "end": {"date": "2026-11-26"}})
    svc.ev.add({"summary": "지난 일정", "start": {"dateTime": "2026-11-20T10:00:00+09:00"},
                "end": {"dateTime": "2026-11-20T11:00:00+09:00"}})
    svc.ev.add({"summary": "취소됨", "status": "cancelled", "start": {"dateTime": "2026-11-24T09:00:00+09:00"},
                "end": {"dateTime": "2026-11-24T10:00:00+09:00"}})
    return GoogleCalendarStore(settings, service=svc), svc.ev


@pytest.fixture(params=["local", "google"])
def store(request, settings):
    return seed_local(settings) if request.param == "local" else seed_google(settings)[0]


def reminder(plan_id: int = 7) -> NewAgentEvent:
    return NewAgentEvent(title="교통편 예매하기", start_at=t("2026-11-17T09:00:00"), end_at=t("2026-11-17T09:30:00"),
                         kind="booking_reminder_outbound", plan_id=plan_id, reminder_minutes=0)


# ---- 두 구현체 공통 ----

def test_list_overlapping_events(store):
    evs = store.list_events(t("2026-11-24T00:00:00"), t("2026-11-26T00:00:00"))
    assert [e.title for e in evs] == ["팀 회의", "가족 행사"]
    meeting, family = evs
    assert (meeting.start_at, meeting.end_at, meeting.all_day) == (t("2026-11-24T15:00:00"), t("2026-11-24T16:00:00"), False)
    assert (family.start_at, family.end_at, family.all_day) == (t("2026-11-25T00:00:00"), t("2026-11-26T00:00:00"), True)
    assert not meeting.created_by_agent


def test_range_edges_are_exclusive(store):
    assert store.list_events(t("2026-11-24T16:00:00"), t("2026-11-24T23:00:00")) == []  # 16:00 에 끝난 일정
    assert len(store.list_events(t("2026-11-24T15:59:00"), t("2026-11-24T16:00:00"))) == 1


def test_create_list_update_delete_agent_event(store):
    created = store.create_event(reminder())
    assert created.created_by_agent and created.kind == "booking_reminder_outbound" and created.plan_id == 7

    assert [e.id for e in store.list_agent_events(7)] == [created.id]
    assert store.list_agent_events(8) == []

    moved = store.update_event_time(created.id, t("2026-11-18T09:00:00"), t("2026-11-18T09:30:00"))
    assert moved.start_at == t("2026-11-18T09:00:00")
    assert [e.start_at for e in store.list_agent_events(7)] == [t("2026-11-18T09:00:00")]

    store.delete_event(created.id)
    assert store.list_agent_events(7) == []


def test_user_events_cannot_be_changed(store):
    user_event = store.list_events(t("2026-11-24T00:00:00"), t("2026-11-25T00:00:00"))[0]
    with pytest.raises(ApiError) as e:
        store.update_event_time(user_event.id, t("2026-11-24T17:00:00"), t("2026-11-24T18:00:00"))
    assert e.value.code is ErrorCode.NOT_FOUND
    with pytest.raises(ApiError) as e:
        store.delete_event(user_event.id)
    assert e.value.code is ErrorCode.NOT_FOUND
    assert len(store.list_events(t("2026-11-24T00:00:00"), t("2026-11-25T00:00:00"))) == 1


def test_missing_event_is_not_found(store):
    with pytest.raises(ApiError) as e:
        store.delete_event("nosuchevent")
    assert e.value.code is ErrorCode.NOT_FOUND


def test_delete_user_event_only_deletes_user_events(store):
    user_event = store.list_events(t("2026-11-24T00:00:00"), t("2026-11-25T00:00:00"))[0]
    agent_event = store.create_event(reminder())

    with pytest.raises(ApiError) as e:
        store.delete_user_event(agent_event.id)
    assert e.value.code is ErrorCode.NOT_FOUND

    store.delete_user_event(user_event.id)
    assert store.list_events(t("2026-11-24T00:00:00"), t("2026-11-25T00:00:00")) == []
    assert [e.id for e in store.list_agent_events(7)] == [agent_event.id]

    with pytest.raises(ApiError) as e:
        store.delete_user_event("nosuchevent")
    assert e.value.code is ErrorCode.NOT_FOUND


# ---- Google 전용 ----

def test_google_body_has_agent_tag_and_popup(settings):
    st, ev = seed_google(settings)
    st.create_event(reminder())
    body = next(kw["body"] for name, kw in ev.calls if name == "insert")
    assert body["extendedProperties"]["private"] == {
        AGENT_KEY: AGENT_VALUE,
        "kind": "booking_reminder_outbound",
        "plan_id": "7",
        "category": schedule.INTERVIEW_CATEGORY,
        "author": schedule.AGENT_AUTHOR,
    }
    assert body["colorId"] == schedule.INTERVIEW_COLOR_ID
    assert body["source"]["title"] == schedule.AGENT_AUTHOR
    assert f"카테고리: {schedule.INTERVIEW_CATEGORY}" in body["description"]
    assert f"작성자: {schedule.AGENT_AUTHOR}" in body["description"]
    assert body["reminders"] == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}
    assert body["start"] == {"dateTime": "2026-11-17T09:00:00+09:00", "timeZone": "Asia/Seoul"}


def test_google_dedicated_interview_calendar(settings):
    class FakeCalendarList:
        def __init__(self, cals):
            self.cals = cals
            self.patched = []

        def list(self, **kw):
            return _Req(lambda: {"items": list(self.cals)})

        def patch(self, calendarId, body):
            def run():
                self.patched.append((calendarId, body))
                return {"id": calendarId, **body}
            return _Req(run)

    class FakeCalendars:
        def __init__(self, cals):
            self.cals = cals
            self.created = []

        def insert(self, body):
            def run():
                cal = {"id": f"cal_{len(self.cals) + 1}", "summary": body["summary"]}
                self.cals.append(cal)
                self.created.append(body)
                return cal
            return _Req(run)

    class FullFakeService(FakeService):
        def __init__(self, initial=None):
            super().__init__()
            self.cals = list(initial or [])
            self._cal_list = FakeCalendarList(self.cals)
            self._cals = FakeCalendars(self.cals)
            self.insert_calendar_ids = []
            orig_insert = self.ev.insert

            def tracked_insert(calendarId, body):
                self.insert_calendar_ids.append(calendarId)
                return orig_insert(calendarId=calendarId, body=body)

            self.ev.insert = tracked_insert

        def calendarList(self):
            return self._cal_list

        def calendars(self):
            return self._cals

    # 1) "면접" 캘린더가 없으면 새로 만들고 그 캘린더에 저장
    svc1 = FullFakeService()
    st1 = GoogleCalendarStore(settings, service=svc1)
    st1.create_event(reminder())
    assert st1._dedicated_calendar is True
    assert st1.target_calendar_label == f"Google Calendar ({schedule.INTERVIEW_CATEGORY})"
    assert len(svc1._cals.created) == 1 and svc1._cals.created[0]["summary"] == schedule.INTERVIEW_CATEGORY
    assert svc1._cal_list.patched == [("cal_1", {"colorId": schedule.INTERVIEW_COLOR_ID})]
    assert svc1.insert_calendar_ids == ["cal_1"]

    # 2) 이미 "면접" 캘린더가 있으면 새로 만들지 않고 재사용
    svc2 = FullFakeService(initial=[{"id": "existing_iv_cal", "summary": schedule.INTERVIEW_CATEGORY}])
    st2 = GoogleCalendarStore(settings, service=svc2)
    st2.create_event(reminder())
    assert st2._dedicated_calendar is True
    assert svc2._cals.created == []
    assert svc2.insert_calendar_ids == ["existing_iv_cal"]


def test_google_pages_and_skips_cancelled(settings):
    st, ev = seed_google(settings)
    evs = st.list_events(t("2026-11-01T00:00:00"), t("2026-12-01T00:00:00"))
    assert [e.title for e in evs] == ["지난 일정", "팀 회의", "가족 행사"]  # 페이지 2개, 취소 일정 제외
    first_list = next(kw for name, kw in ev.calls if name == "list")
    assert first_list["singleEvents"] is True  # 반복 일정 펼침


def test_google_checks_tag_before_patch(settings):
    st, ev = seed_google(settings)
    user_id = next(iter(ev.items))
    with pytest.raises(ApiError):
        st.update_event_time(user_id, t("2026-11-24T17:00:00"), t("2026-11-24T18:00:00"))
    assert not any(name == "patch" for name, _ in ev.calls)


def test_google_cancelled_agent_event_is_not_found(settings):
    st, ev = seed_google(settings)
    created = st.create_event(reminder())
    ev.items[created.id]["status"] = "cancelled"  # 삭제된 일정이 get 으로 조회되는 경우
    with pytest.raises(ApiError) as e:
        st.update_event_time(created.id, t("2026-11-18T09:00:00"), t("2026-11-18T09:30:00"))
    assert e.value.code is ErrorCode.NOT_FOUND


def test_from_google_converts_utc_to_kst():
    e = from_google({"id": "x", "summary": "UTC", "start": {"dateTime": "2026-11-24T06:00:00Z"},
                     "end": {"dateTime": "2026-11-24T07:00:00Z"}})
    assert e.start_at.isoformat() == "2026-11-24T15:00:00+09:00"


def test_get_store_selection(settings):
    google_live = dataclasses.replace(settings, schedule_backend=ScheduleBackend.GOOGLE, tool_mode=ToolMode.LIVE,
                                      google_token_file=settings.db_path.parent / "none.json")
    assert isinstance(schedule.get_store(settings), LocalScheduleStore)
    assert isinstance(schedule.get_store(dataclasses.replace(google_live, tool_mode=ToolMode.REPLAY)),
                      LocalScheduleStore)  # replay 는 네트워크 없이 로컬
    with pytest.raises(ApiError) as e:
        schedule.get_store(google_live)  # 토큰 없음
    assert e.value.code is ErrorCode.MISSING_API_KEY


# ---- L1 ----

def test_list_schedule_output_shape(settings, store):
    r = schedule.list_schedule("2026-11-24T00:00:00", "2026-11-26T00:00:00", settings=settings, store=store)
    assert r.ok
    assert r.data["events"][0] == {"title": "팀 회의", "start_at": "2026-11-24T15:00:00+09:00",
                                   "end_at": "2026-11-24T16:00:00+09:00", "all_day": False,
                                   "created_by_agent": False}
    assert r.data["events"][1]["all_day"] is True


def test_list_schedule_empty_is_ok(settings):
    r = schedule.list_schedule("2026-12-01T00:00:00", "2026-12-02T00:00:00", settings=settings)
    assert r.ok and r.data["events"] == []
    assert "로컬 일정" in r.meta.basis


@pytest.mark.parametrize(("a", "b"), [
    ("2026-11-24T10:00:00", "2026-11-24T09:00:00"),  # 거꾸로
    ("2026-11-01T00:00:00", "2027-01-15T00:00:00"),  # 62일 초과
    ("내일", "2026-11-24T09:00:00"),                  # 형식 오류
])
def test_list_schedule_invalid_range(settings, a, b):
    assert schedule.list_schedule(a, b, settings=settings).error.code is ErrorCode.INVALID_INPUT


def test_list_schedule_auth_failure_is_reported(settings):
    class Expired:
        def list_events(self, *_):
            raise ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다.")

    r = schedule.list_schedule("2026-11-24T00:00:00", "2026-11-25T00:00:00", settings=settings, store=Expired())
    assert r.error.code is ErrorCode.AUTH_FAILED
