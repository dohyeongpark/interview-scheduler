"""M4 저장소 — 계획(동선 안 → 행, 수정, 겹침), 면접 초안·수정, 메일 기록, 설정, 로그 세션 목록."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.db import init_db
from app.repositories import interviews as iv_repo
from app.repositories import plans as plan_repo
from app.repositories.logs import list_sessions
from app.repositories.mails import get_mail, record_mail
from app.repositories.settings import get_user_settings, update_user_settings

S1_IV = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00", "end_at": "2026-11-24T15:00:00+09:00",
         "address": "서울 강남구 테헤란로 212"}


@pytest.fixture
def db(tmp_path):
    return init_db(tmp_path / "t.db")


@pytest.fixture(scope="module")
def s1_options():
    from tests.agents.test_judge_node import ctx, round_, state_for
    st, _ = round_(state_for("14:00", "15:00", {"budget_krw": 120000}), ctx())
    return {o["kind"]: o for o in st["route_options"]}


@pytest.fixture(scope="module")
def s2_overnight():
    from tests.agents.test_judge_node import ctx, round_, state_for
    rt = ctx()
    st, _ = round_(state_for("09:00", constraints={"earliest_departure": "07:30", "budget_krw": 150000}), rt)
    st, _ = round_(st, rt)
    return next(o for o in st["route_options"] if o["kind"] == "OVERNIGHT")


# ---- 계획 ----

def test_create_plan_from_s1_option(db, s1_options):
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    pid = plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)
    p = plan_repo.get_plan(pid, db)
    assert p.kind == "SAME_DAY" and p.plan_date == date(2026, 11, 24)
    assert p.outbound_depart_at.isoformat() == "2026-11-24T09:56:00+09:00"
    assert p.outbound_arrive_at.isoformat() == "2026-11-24T12:40:00+09:00"
    assert p.return_arrive_at.isoformat() == "2026-11-24T18:05:00+09:00"
    assert p.round_trip_cost_krw == 81100 and p.over_budget is False and p.booking_due_date == date(2026, 11, 17)
    train = p.outbound_legs[1]
    assert (train["mode"], train["name"], train["service_no"], train["from"], train["to"]) == (
        "TRAIN", "KTX", "392", "동대구", "수서")
    assert p.outbound_legs[0]["duration_min"] == 14 and p.return_legs[1]["service_no"] == "341"
    assert p.lodging_status is None


def test_saved_plan_feeds_calendar_sync(db, s1_options):
    from app.tools.schedule import desired_events
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    p = plan_repo.get_plan(plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db), db)
    events, _ = desired_events(p, datetime.fromisoformat("2026-11-10T09:00:00+09:00"))
    assert [e.kind for e in events] == ["interview", "booking_reminder_outbound", "booking_reminder_return"]
    assert "TRAIN KTX 392 동대구 수서" in events[1].description


def test_overnight_plan(db, s2_overnight):
    iid = iv_repo.create_interview("s_1", {**S1_IV, "start_at": "2026-11-24T09:00:00+09:00", "end_at": None}, db_path=db)
    p = plan_repo.get_plan(plan_repo.create_plan_from_option(iid, s2_overnight, db), db)
    assert p.kind == "OVERNIGHT" and p.plan_date == date(2026, 11, 23)        # 이동 날짜 = 전날
    assert p.lodging_cap_krw == 69400 and p.lodging_status == "NOT_BOOKED"
    assert p.outbound_legs[2]["to"] == "숙소(면접장 근처)" and p.return_legs is None   # 종료 미확인 → 귀가편 미정
    assert p.lodging_area and "숙박" in p.lodging_area


def test_create_plan_errors(db, s1_options):
    with pytest.raises(LookupError):
        plan_repo.create_plan_from_option(999, s1_options["SAME_DAY"], db)
    iid = iv_repo.create_interview("s_1", {"company": "x"}, db_path=db)
    with pytest.raises(ValueError):
        plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)


def test_update_and_delete_plan(db, s1_options):
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    pid = plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)
    p = plan_repo.update_plan(pid, {"outbound_status": "BOOKED", "needs_review": True,
                                    "calendar_event_ids": ["e1"]}, db)
    assert p.outbound_status == "BOOKED" and p.needs_review is True and p.calendar_event_ids == ["e1"]
    with pytest.raises(ValueError, match="round_trip_cost_krw"):
        plan_repo.update_plan(pid, {"round_trip_cost_krw": 1}, db)               # 계산 값은 못 고침
    with pytest.raises(LookupError):
        plan_repo.update_plan(999, {"needs_review": True}, db)
    assert plan_repo.delete_plan(pid, db) and not plan_repo.delete_plan(pid, db)
    assert plan_repo.get_plan(pid, db) is None


def test_overlaps_between_saved_plans(db, s1_options):
    a = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    b = iv_repo.create_interview("s_1", {**S1_IV, "company": "다라상사", "start_at": "2026-11-24T16:00:00+09:00",
                                         "end_at": "2026-11-24T17:00:00+09:00"}, db_path=db)
    pa = plan_repo.create_plan_from_option(a, s1_options["SAME_DAY"], db)
    pb = plan_repo.create_plan_from_option(b, s1_options["BUDGET"], db)
    [o] = plan_repo.overlaps_for(plan_repo.get_plan(pa, db), db)
    assert o.plan_id == pb and o.label == "다라상사"
    assert [x.plan_id for x in plan_repo.overlaps_for(plan_repo.get_plan(pb, db), db)] == [pa]
    assert [p.id for p in plan_repo.list_plans(db)] == [pb, pa]               # 날짜 → 집 출발 순 (저가형 06:26 먼저)


# ---- 면접 ----

def test_upsert_draft_then_confirm_then_edit(db, s1_options):
    iid = iv_repo.upsert_draft("s_1", {**S1_IV, "source_quotes": {"start_at": "오후 2시"}}, db_path=db)
    assert iv_repo.get_interview(iid, db)["status"] == "DRAFT"
    assert iv_repo.upsert_draft("s_1", {**S1_IV, "company": "가나전자(주)"}, iid, db_path=db) == iid
    assert iv_repo.get_interview(iid, db)["company"] == "가나전자(주)"
    out = iv_repo.update_interview(iid, {"company": "가나전자"}, confirm=True, db_path=db)
    assert out["interview"]["status"] == "CONFIRMED" and out["interview"]["change_history"] == []   # 초안 수정은 이력 없음
    iv_repo.upsert_draft("s_1", {**S1_IV, "company": "덮어쓰기"}, iid, db_path=db)
    assert iv_repo.get_interview(iid, db)["company"] == "가나전자"           # 확인된 면접은 대화로 덮어쓰지 않음
    pid = plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)
    out = iv_repo.update_interview(iid, {"start_at": "2026-11-24T16:00:00+09:00"}, confirm=True, db_path=db)
    assert out["affected_plans"] == [{"id": pid, "booked": []}]              # 확인된 면접 수정 → 이력·재검토
    assert out["interview"]["change_history"][-1]["source"] == "USER_EDIT"
    assert plan_repo.get_plan(pid, db).needs_review is True


def test_update_interview_errors_and_delete(db):
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    with pytest.raises(ValueError):
        iv_repo.update_interview(iid, {"status": "x"}, confirm=False, db_path=db)
    with pytest.raises(LookupError):
        iv_repo.update_interview(999, {}, confirm=True, db_path=db)
    assert [i["id"] for i in iv_repo.list_interviews("s_1", db)] == [iid] and iv_repo.list_interviews("s_x", db) == []
    assert iv_repo.delete_interview(iid, db)


def test_delete_interview_with_plan_refused(db, s1_options):
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)
    with pytest.raises(ValueError, match="계획을 먼저"):
        iv_repo.delete_interview(iid, db)


# ---- 메일·설정·로그 ----

def test_record_mail(db):
    record_mail("m1", "th1", "2026-11-18T10:00:00+09:00", "CONFIRMED", db_path=db)
    record_mail("m1", "th1", "2026-11-18T10:00:00+09:00", "CHANGE_NOTICE", db_path=db)
    m = get_mail("m1", db)
    assert m["notice_type"] == "CHANGE_NOTICE" and m["processed_at"] and get_mail("x", db) is None


def test_settings_update(db):
    s = update_user_settings({"home_address": "대구 중구 반월당역", "budget_krw": 120000, "arrival_buffer_min": 50}, db)
    assert s["home_address"] == "대구 중구 반월당역" and s["arrival_buffer_min"] == 50
    with pytest.raises(ValueError):
        update_user_settings({"google_status": "CONNECTED"}, db)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        update_user_settings({"arrival_buffer_min": 90}, db)                   # DB CHECK (30~60)
    assert get_user_settings(db)["arrival_buffer_min"] == 50


def test_list_sessions(db):
    from app.agents.logging_agent import LoggingAgent
    from app.events import EventBus, RunEmitter
    bus = EventBus()
    LoggingAgent(db).attach(bus)
    a1 = RunEmitter(bus, "s_a"); a1.node_start("analyze"); a1.replan("plan", 1, ["x"], "y")
    RunEmitter(bus, "s_a").error("execute", "E", "m")
    RunEmitter(bus, "s_b").node_start("analyze")
    rows = list_sessions(db)
    assert [r["session_id"] for r in rows] == ["s_b", "s_a"]
    a = rows[1]
    assert (a["runs"], a["events"], a["errors"], a["replans"]) == (2, 3, 1, 1)
