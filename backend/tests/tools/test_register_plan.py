"""L2 register_plan_to_calendar — 예매 알림·교통편 일정 동기화."""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime

import pytest
from test_schedule import FakeService  # 같은 폴더의 가짜 Calendar service

from app.config import ToolMode, get_settings
from app.db import connect, init_db, now_iso
from app.repositories.plans import get_plan
from app.schemas.tool import ErrorCode
from app.tools import schedule
from app.tools.schedule import AGENT_KEY, AGENT_VALUE, GoogleCalendarStore, LocalScheduleStore

KST = "+09:00"
BEFORE = datetime.fromisoformat("2026-11-10T12:00:00+09:00")  # 예매 권장 시점(11/17) 전


def t(s: str) -> str:
    return s + KST


@pytest.fixture
def settings(tmp_path):
    return dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, db_path=init_db(tmp_path / "t.db"))


def add_plan(settings, *, start_at=t("2026-11-24T14:00:00"), company="ABC전자", with_return=True,
             return_cost_krw=None, outbound_status="NOT_BOOKED", return_status="NOT_BOOKED") -> int:
    with connect(settings.db_path) as conn:
        iid = conn.execute(
            "INSERT INTO interviews (session_id, source, company, start_at, end_at, location_name, address, "
            "status, created_at, updated_at) VALUES ('s', 'PASTE', ?, ?, ?, '멀티캠퍼스 역삼', "
            "'서울 강남구 테헤란로 212', 'CONFIRMED', ?, ?)",
            (company, start_at, t("2026-11-24T15:00:00") if start_at else None, now_iso(), now_iso()),
        ).lastrowid
        legs = json.dumps([{"mode": "KTX", "service_no": "302", "from": "동대구", "to": "수서"}], ensure_ascii=False)
        pid = conn.execute(
            "INSERT INTO travel_plans (interview_id, plan_date, kind, outbound_legs, outbound_depart_at, "
            "outbound_arrive_at, return_legs, return_depart_at, return_arrive_at, return_cost_krw, outbound_status, return_status, "
            "booking_due_date, created_at, updated_at) VALUES (?, '2026-11-24', 'SAME_DAY', ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "'2026-11-17', ?, ?)",
            (iid, legs, t("2026-11-24T10:20:00"), t("2026-11-24T12:07:00"),
             "[]" if with_return else None,
             t("2026-11-24T16:34:00") if with_return else None, t("2026-11-24T18:21:00") if with_return else None,
             return_cost_krw, outbound_status, return_status, now_iso(), now_iso()),
        ).lastrowid
    return pid


def set_plan(settings, pid: int, **cols) -> None:
    with connect(settings.db_path) as conn:
        for k, v in cols.items():
            conn.execute(f"UPDATE travel_plans SET {k} = ? WHERE id = ?", (v, pid))


def set_interview_start(settings, pid: int, start_at: str) -> None:
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE interviews SET start_at = ? WHERE id = (SELECT interview_id FROM travel_plans WHERE id = ?)",
                     (start_at, pid))


def run(settings, pid, now=BEFORE, store=None):
    return schedule.register_plan_to_calendar(pid, settings=settings, store=store, now=now)


def agent_events(settings, pid):
    return {e.kind: e for e in LocalScheduleStore(settings).list_agent_events(pid)}


# ---- 저장소 ----

def test_get_plan_reads_json_and_interview(settings):
    pid = add_plan(settings)
    plan = get_plan(pid, settings.db_path)
    assert plan.outbound_legs[0]["service_no"] == "302"
    assert plan.interview.company == "ABC전자"
    assert plan.interview.start_at.isoformat() == "2026-11-24T14:00:00+09:00"
    assert get_plan(9999, settings.db_path) is None


# ---- 예매 전 ----

def test_not_booked_creates_reminders_seven_days_before(settings):
    pid = add_plan(settings)
    r = run(settings, pid)
    assert r.ok, r.error
    assert sorted(x["kind"] for x in r.data["created"]) == [
        "booking_reminder_outbound", "booking_reminder_return", "interview"
    ]
    assert r.data["warnings"] == []
    evs = agent_events(settings, pid)
    iv_ev = evs["interview"]
    assert iv_ev.title == "[면접] ABC전자"
    assert (iv_ev.start_at.isoformat(), iv_ev.end_at.isoformat()) == (
        "2026-11-24T14:00:00+09:00", "2026-11-24T15:00:00+09:00"
    )
    rem = evs["booking_reminder_outbound"]
    assert rem.start_at.isoformat() == "2026-11-17T09:00:00+09:00"
    assert rem.end_at.isoformat() == "2026-11-17T09:30:00+09:00"
    assert rem.title == "[교통편 예매] ABC전자 가는 편"
    assert set(get_plan(pid, settings.db_path).calendar_event_ids) == {
        "interview", "booking_reminder_outbound", "booking_reminder_return"
    }


def test_idempotent(settings):
    pid = add_plan(settings)
    run(settings, pid)
    r = run(settings, pid)
    assert r.data["created"] == [] and r.data["updated"] == [] and r.data["deleted"] == []
    assert len(r.data["kept"]) == 3
    assert len(agent_events(settings, pid)) == 3


def test_past_due_uses_next_hour_and_is_not_moved_again(settings):
    pid = add_plan(settings)
    r = run(settings, pid, now=datetime.fromisoformat("2026-11-20T10:20:00+09:00"))
    assert agent_events(settings, pid)["booking_reminder_outbound"].start_at.isoformat() == "2026-11-20T11:00:00+09:00"
    assert any("권장 예매 시점(11/17)이 지났습니다" in w for w in r.data["warnings"])

    r = run(settings, pid, now=datetime.fromisoformat("2026-11-20T15:40:00+09:00"))
    assert r.data["updated"] == [] and len(r.data["kept"]) == 3  # 다음 정시로 계속 밀지 않음


# ---- 예매 후 ----

def test_booked_leg_gets_transport_event_and_reminder_removed(settings):
    pid = add_plan(settings)
    run(settings, pid)
    set_plan(settings, pid, outbound_status="BOOKED")
    r = run(settings, pid)

    assert [x["kind"] for x in r.data["created"]] == ["outbound"]
    assert [x["kind"] for x in r.data["deleted"]] == ["booking_reminder_outbound"]
    evs = agent_events(settings, pid)
    assert set(evs) == {"interview", "outbound", "booking_reminder_return"}
    assert (evs["outbound"].start_at.isoformat(), evs["outbound"].end_at.isoformat()) == (
        "2026-11-24T10:20:00+09:00", "2026-11-24T12:07:00+09:00")
    assert evs["outbound"].title == "[면접 이동] ABC전자 가는 편"


def test_booked_back_to_not_booked_restores_reminder(settings):
    pid = add_plan(settings, outbound_status="BOOKED")
    run(settings, pid)
    set_plan(settings, pid, outbound_status="NOT_BOOKED")
    r = run(settings, pid)
    assert [x["kind"] for x in r.data["deleted"]] == ["outbound"]
    assert "booking_reminder_outbound" in agent_events(settings, pid)


def test_return_without_times(settings):
    pid = add_plan(settings, with_return=False, return_cost_krw=37500)  # 면접 종료 미확인 → 귀가편 시각 없음, 요금만 있음
    r = run(settings, pid)
    rem = agent_events(settings, pid)["booking_reminder_return"]
    assert rem is not None
    set_plan(settings, pid, return_status="BOOKED")
    r = run(settings, pid)
    assert "return" not in agent_events(settings, pid)
    assert any("시각이 없어" in w for w in r.data["warnings"])


def test_one_way_skips_return_reminder_and_remove_clears_all(settings):
    pid = add_plan(settings, with_return=False, return_cost_krw=None)  # 편도
    r = run(settings, pid)
    assert set(agent_events(settings, pid)) == {"interview", "booking_reminder_outbound"}
    rem = schedule.remove_plan_from_calendar(pid, settings=settings)
    assert rem.ok and len(rem.data["deleted"]) == 2
    assert agent_events(settings, pid) == {}
    assert get_plan(pid, settings.db_path).calendar_event_ids is None


# ---- 면접 변경 (SPEC §2.6) ----

def test_interview_change_moves_events(settings):
    pid = add_plan(settings, outbound_status="BOOKED")
    run(settings, pid)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE interviews SET start_at = ?, end_at = ? WHERE id = (SELECT interview_id FROM travel_plans WHERE id = ?)",
                     (t("2026-11-26T16:00:00"), t("2026-11-26T17:00:00"), pid))
    set_plan(settings, pid, outbound_depart_at=t("2026-11-26T12:20:00"), outbound_arrive_at=t("2026-11-26T14:07:00"))
    r = run(settings, pid)

    assert sorted(x["kind"] for x in r.data["updated"]) == ["booking_reminder_return", "interview", "outbound"]
    assert r.data["created"] == [] and r.data["deleted"] == []
    evs = agent_events(settings, pid)
    assert evs["interview"].start_at.isoformat() == "2026-11-26T16:00:00+09:00"
    assert evs["booking_reminder_return"].start_at.isoformat() == "2026-11-19T09:00:00+09:00"
    assert evs["outbound"].start_at.isoformat() == "2026-11-26T12:20:00+09:00"


# ---- 다른 일정은 건드리지 않음 ----

def test_user_events_and_other_plans_untouched(settings):
    store = LocalScheduleStore(settings)
    store.add_user_event("팀 회의", "2026-11-17T09:00:00", "2026-11-17T10:00:00")
    p1, p2 = add_plan(settings), add_plan(settings, company="XYZ")
    run(settings, p1)
    run(settings, p2)
    set_plan(settings, p1, outbound_status="BOOKED", return_status="BOOKED")
    run(settings, p1)

    titles = [e.title for e in store.list_events(datetime.fromisoformat(t("2026-11-01T00:00:00")),
                                                 datetime.fromisoformat(t("2026-12-01T00:00:00")))]
    assert "팀 회의" in titles
    assert set(agent_events(settings, p2)) == {"interview", "booking_reminder_outbound", "booking_reminder_return"}


# ---- 실패 ----

def test_plan_not_found(settings):
    assert run(settings, 9999).error.code is ErrorCode.NOT_FOUND


def test_invalid_plan_id(settings):
    assert run(settings, 0).error.code is ErrorCode.INVALID_INPUT


def test_interview_without_start(settings):
    pid = add_plan(settings, start_at=None)
    assert run(settings, pid).error.code is ErrorCode.INVALID_INPUT


# ---- Google 구현체 ----

def test_google_store_tags_events_with_plan(settings):
    svc = FakeService()
    pid = add_plan(settings)
    r = run(settings, pid, store=GoogleCalendarStore(settings, service=svc))
    assert r.ok and r.meta.basis.startswith("Google Calendar")
    assert r.data["category"] == schedule.INTERVIEW_CATEGORY
    assert r.data["author"] == schedule.AGENT_AUTHOR
    assert r.data["dedicated_calendar"] is False
    bodies = [kw["body"] for name, kw in svc.ev.calls if name == "insert"]
    assert len(bodies) == 3
    for body in bodies:
        priv = body["extendedProperties"]["private"]
        assert priv[AGENT_KEY] == AGENT_VALUE and priv["plan_id"] == str(pid)
        assert priv["category"] == schedule.INTERVIEW_CATEGORY
        assert priv["author"] == schedule.AGENT_AUTHOR
        assert body["source"]["title"] == schedule.AGENT_AUTHOR
    rem_bodies = [b for b in bodies if b["extendedProperties"]["private"]["kind"].startswith("booking_reminder")]
    assert len(rem_bodies) == 2 and all(b["reminders"]["overrides"] == [{"method": "popup", "minutes": 0}] for b in rem_bodies)

    r = run(settings, pid, store=GoogleCalendarStore(settings, service=svc))
    assert len(r.data["kept"]) == 3 and r.data["created"] == []


def test_delete_conflicting_events_removes_only_overlapping_timed_user_events(settings):
    store = LocalScheduleStore(settings)
    store.add_user_event("SSAFY", "2026-11-24T09:00:00", "2026-11-24T18:00:00")         # 겹침 → 삭제 대상
    store.add_user_event("아침 운동", "2026-11-24T07:00:00", "2026-11-24T08:00:00")      # 안 겹침 → 유지
    store.add_user_event("종일 휴가", "2026-11-24T00:00:00", all_day=True)               # 종일 일정 → 유지
    other_pid = add_plan(settings, company="OTHER")
    run(settings, other_pid, store=store)

    pid = add_plan(settings)
    res = schedule.delete_conflicting_events(pid, settings=settings, store=store)
    assert res.ok
    assert [d["title"] for d in res.data["deleted"]] == ["SSAFY"]

    remaining = store.list_events(datetime.fromisoformat(t("2026-11-24T00:00:00")),
                                  datetime.fromisoformat(t("2026-11-25T00:00:00")))
    remaining_user_titles = [e.title for e in remaining if not e.created_by_agent]
    assert remaining_user_titles == ["종일 휴가", "아침 운동"] or set(remaining_user_titles) == {"아침 운동", "종일 휴가"}
    assert len(agent_events(settings, other_pid)) == 3


# ---- 순수 함수 ----

def test_desired_events_without_store(settings):
    plan = get_plan(add_plan(settings, outbound_status="BOOKED"), settings.db_path)
    want, warnings = schedule.desired_events(plan, BEFORE)
    assert [d.kind for d in want] == ["interview", "outbound", "booking_reminder_return"]
    assert "KTX 302 동대구 수서" in want[1].description
    assert "면접: ABC전자 2026-11-24 14:00 / 멀티캠퍼스 역삼" in want[2].description
    assert warnings == []
