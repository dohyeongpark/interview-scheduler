"""/api/plans — 채팅 동선 안 저장, 겹침, 수정 경고, 삭제 (SPEC §6.4)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.agents.plan_checks import PlanEditError, plan_warnings
from app.main import create_app
from app.repositories import interviews as iv_repo
from app.schemas.extract import IntentOutput
from tests.agents.test_agent_e2e import S1, S2, agent_for
from tests.api.test_chat_api import S1_TEXT


def setup(queues):
    agent, _ = agent_for(queues)
    return TestClient(create_app(agent.settings, agent=agent, validate=False)), agent


def chat_and_save(c, text=S1_TEXT, kind="SAME_DAY"):
    body = c.post("/api/chat", json={"message": text}).json()
    opt = next(o for o in body["route_options"] if o["kind"] == kind)
    r = c.post("/api/plans", json={"session_id": body["session_id"], "interview_id": body["interview_id"],
                                   "route_option_id": opt["option_id"]})
    return body, r


def test_save_plan_from_chat():
    c, agent = setup(S1())
    with c:
        body, r = chat_and_save(c)
        assert r.status_code == 201
        out = r.json()
        assert out["plan"]["kind"] == "SAME_DAY" and out["plan"]["round_trip_cost_krw"] == 81100
        assert out["plan"]["interview"]["id"] == body["interview_id"] and out["overlaps"] == []
        assert out["warnings"] == ["면접 정보가 아직 확인되지 않았습니다. 면접 일시·장소를 확인해 주세요."]   # DRAFT
        state = agent.graph.get_state({"configurable": {"thread_id": body["session_id"]}}).values
        assert state["selected_option_id"] == body["route_options"][0]["option_id"]
        assert [p["plan"]["id"] for p in c.get("/api/plans").json()] == [out["plan"]["id"]]
        assert c.get(f"/api/plans/{out['plan']['id']}").json()["plan"]["outbound_legs"][1]["service_no"] == "392"


def test_overlap_listed_but_saved():
    q = S1()
    q[IntentOutput].append(q[IntentOutput][0])     # 같은 날 같은 시간 두 번째 면접 (다른 세션)
    c, agent = setup(q)
    with c:
        _, first = chat_and_save(c)
        _, second = chat_and_save(c)
        assert second.status_code == 201
        ov = second.json()["overlaps"]
        assert [o["plan_id"] for o in ov] == [first.json()["plan"]["id"]]
        assert any("겹칩니다" in w for w in second.json()["warnings"])
        assert c.get(f"/api/plans/{first.json()['plan']['id']}").json()["overlaps"][0]["plan_id"] == \
            second.json()["plan"]["id"]


def test_save_errors():
    c, agent = setup(S1())
    with c:
        body = c.post("/api/chat", json={"message": S1_TEXT}).json()
        sid, iid = body["session_id"], body["interview_id"]
        r = c.post("/api/plans", json={"session_id": sid, "interview_id": iid, "route_option_id": "nope"})
        assert r.status_code == 404 and r.json()["error"]["code"] == "OPTION_NOT_FOUND"
        r = c.post("/api/plans", json={"session_id": sid, "interview_id": 999, "route_option_id": "x"})
        assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
        other = iv_repo.create_interview("s_x", {"company": "x", "start_at": "2026-11-24T14:00:00+09:00"},
                                         db_path=agent.settings.db_path)
        r = c.post("/api/plans", json={"session_id": sid, "interview_id": other,
                                       "route_option_id": body["route_options"][0]["option_id"]})
        assert r.status_code == 409 and r.json()["error"]["code"] == "INTERVIEW_MISMATCH"


def test_patch_booking_and_time_warnings():
    c, agent = setup(S1())
    with c:
        _, r = chat_and_save(c)
        pid = r.json()["plan"]["id"]
        r = c.patch(f"/api/plans/{pid}", json={"outbound_status": "BOOKED"})
        assert r.status_code == 200 and r.json()["plan"]["outbound_status"] == "BOOKED" and r.json()["warnings"] == []
        r = c.patch(f"/api/plans/{pid}", json={"outbound_depart_at": "2026-11-24T11:00:00+09:00",
                                               "outbound_arrive_at": "2026-11-24T13:40:00+09:00",
                                               "return_depart_at": "2026-11-24T14:30:00+09:00"})
        w = r.json()["warnings"]
        assert "면접장 도착 13:40 이 도착 기준 13:15(면접 45분 전)보다 25분 늦습니다." in w
        assert any("면접 종료 15:00 보다 이릅니다" in x for x in w)
        r = c.patch(f"/api/plans/{pid}", json={"outbound_arrive_at": "2026-11-24T10:00:00+09:00"})
        assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_TIME"     # 도착이 출발보다 빠름
        assert c.get(f"/api/plans/{pid}").json()["plan"]["outbound_arrive_at"].startswith("2026-11-24T13:40")


def test_patch_recomputes_schedule_conflicts():
    from app.tools.schedule import LocalScheduleStore
    c, agent = setup(S1())
    with c:
        LocalScheduleStore(agent.settings).add_user_event("치과", "2026-11-24T08:00:00+09:00", "2026-11-24T09:00:00+09:00")
        _, r = chat_and_save(c)
        pid = r.json()["plan"]["id"]
        assert r.json()["schedule_conflicts"] == []
        # 출발을 08:30으로 당기면 치과 일정과 겹친다 → PATCH 응답에 바로 반영 + 당일 전체 일정 포함
        r = c.patch(f"/api/plans/{pid}", json={"outbound_depart_at": "2026-11-24T08:30:00+09:00"})
        assert r.status_code == 200
        assert [x["title"] for x in r.json()["schedule_conflicts"]] == ["치과"]
        assert [x["title"] for x in r.json()["day_events"]] == ["치과"]


def test_calendar_sync_lifecycle_and_endpoints():
    from app.tools.schedule import LocalScheduleStore
    c, agent = setup(S1())
    store = LocalScheduleStore(agent.settings)
    with c:
        _, r = chat_and_save(c)
        out = r.json()
        pid = out["plan"]["id"]
        # 1) 저장 시 자동 동기화: 면접 + 가는 편·귀가편 예매 알림 3건
        assert out["calendar_sync"]["synced"] is True and out["calendar_sync"]["created"] == 3
        assert set(out["plan"]["calendar_event_ids"]) == {"interview", "booking_reminder_outbound", "booking_reminder_return"}
        assert {e.kind for e in store.list_agent_events(pid)} == {"interview", "booking_reminder_outbound", "booking_reminder_return"}

        # 2) 예매 완료 PATCH → 알림 삭제, 교통편 일정 등록 자동 반영
        r = c.patch(f"/api/plans/{pid}", json={"outbound_status": "BOOKED"})
        assert r.status_code == 200 and r.json()["calendar_sync"]["synced"] is True
        assert {e.kind for e in store.list_agent_events(pid)} == {"interview", "outbound", "booking_reminder_return"}

        # 3) 면접 시각 PATCH → 캘린더의 [면접] 일정도 새 시각으로 자동 이동
        iid = out["plan"]["interview"]["id"]
        r = c.patch(f"/api/interviews/{iid}", json={"start_at": "2026-11-24T16:00:00+09:00", "end_at": "2026-11-24T17:00:00+09:00"})
        assert r.status_code == 200
        iv_ev = next(e for e in store.list_agent_events(pid) if e.kind == "interview")
        assert iv_ev.start_at.isoformat() == "2026-11-24T16:00:00+09:00"

        # 4) 수동 해제 DELETE /api/plans/{id}/calendar & 수동 재등록 POST /api/plans/{id}/calendar
        r = c.delete(f"/api/plans/{pid}/calendar")
        assert r.status_code == 200 and r.json()["plan"]["calendar_event_ids"] is None
        assert store.list_agent_events(pid) == []
        r = c.post(f"/api/plans/{pid}/calendar")
        assert r.status_code == 200 and r.json()["calendar_sync"]["synced"] is True
        assert len(store.list_agent_events(pid)) == 3

        # 5) 계획 삭제 → 캘린더 에이전트 일정도 함께 정리
        assert c.delete(f"/api/plans/{pid}").status_code == 204
        assert store.list_agent_events(pid) == []


def test_patch_rejects_unknown_or_empty():
    c, _ = setup(S1())
    with c:
        _, r = chat_and_save(c)
        pid = r.json()["plan"]["id"]
        assert c.patch(f"/api/plans/{pid}", json={"round_trip_cost_krw": 1}).status_code == 422
        assert c.patch(f"/api/plans/{pid}", json={}).json()["error"]["message"] == "바꿀 항목이 없습니다."
        assert c.patch(f"/api/plans/{pid}", json={"outbound_status": "DONE"}).status_code == 422
        assert c.patch("/api/plans/999", json={"outbound_status": "BOOKED"}).status_code == 404


def test_overnight_check_in_warning():
    c, _ = setup(S2())
    with c:
        _, r = chat_and_save(c, "S2", kind="OVERNIGHT")
        pid = r.json()["plan"]["id"]
        assert r.json()["plan"]["plan_date"] == "2026-11-23"
        r = c.patch(f"/api/plans/{pid}", json={"lodging_status": "ENTERED", "lodging_name": "역삼 호텔",
                                               "check_in_date": "2026-11-24"})
        assert r.json()["warnings"] == ["체크인 날짜 11/24 가 이동 날짜 11/23 와 다릅니다."]
        r = c.patch(f"/api/plans/{pid}", json={"check_in_date": "2026-11-23"})
        assert r.json()["warnings"] == [] and r.json()["plan"]["lodging_name"] == "역삼 호텔"


def test_delete_plan():
    c, _ = setup(S1())
    with c:
        _, r = chat_and_save(c)
        pid = r.json()["plan"]["id"]
        assert c.delete(f"/api/plans/{pid}").status_code == 204
        assert c.get(f"/api/plans/{pid}").status_code == 404
        assert c.delete(f"/api/plans/{pid}").status_code == 404


def test_needs_review_warning():
    c, agent = setup(S1())
    with c:
        _, r = chat_and_save(c)
        plan = r.json()["plan"]
        iv_repo.update_interview(plan["interview"]["id"], {}, confirm=True, db_path=agent.settings.db_path)
        iv_repo.update_interview(plan["interview"]["id"], {"start_at": "2026-11-24T16:00:00+09:00"}, confirm=True,
                                 db_path=agent.settings.db_path)
        assert "다시 확인이 필요한 계획" in c.get(f"/api/plans/{plan['id']}").json()["warnings"][-1]


def test_replace_conflicts_deletes_overlapping_user_event_and_syncs():
    from datetime import datetime
    from app.tools.schedule import LocalScheduleStore

    c, agent = setup(S1())
    store = LocalScheduleStore(agent.settings)
    store.add_user_event("SSAFY", "2026-11-24T09:00:00", "2026-11-24T18:00:00")
    store.add_user_event("저녁 약속", "2026-11-24T22:00:00", "2026-11-24T23:00:00")
    with c:
        _, saved = chat_and_save(c)
        pid = saved.json()["plan"]["id"]
        assert any(x["title"] == "SSAFY" for x in saved.json()["schedule_conflicts"])

        res = c.post(f"/api/plans/{pid}/replace-conflicts")
        assert res.status_code == 200
        out = res.json()
        assert [d["title"] for d in out["calendar_sync"]["deleted_conflicts"]] == ["SSAFY"]
        assert out["schedule_conflicts"] == []
        assert out["calendar_sync"]["category"] == "면접"
        assert out["calendar_sync"]["author"] == "면접 일정 에이전트"
        assert len(out["plan"]["calendar_event_ids"]) == 3

        rem_user = [e.title for e in store.list_events(
            datetime.fromisoformat("2026-11-24T00:00:00+09:00"),
            datetime.fromisoformat("2026-11-25T00:00:00+09:00"),
        ) if not e.created_by_agent]
        assert rem_user == ["저녁 약속"]


def test_plan_warnings_pure():
    from datetime import date, datetime
    from app.schemas.plan import InterviewSummary, TravelPlan
    p = TravelPlan(id=1, interview_id=1, plan_date=date(2026, 11, 24), kind="SAME_DAY", outbound_legs=[],
                   outbound_depart_at=datetime.fromisoformat("2026-11-24T09:00:00+09:00"),
                   outbound_arrive_at=datetime.fromisoformat("2026-11-24T13:20:00+09:00"),
                   booking_due_date=date(2026, 11, 17), created_at=datetime.now(), updated_at=datetime.now(),
                   interview=InterviewSummary(id=1, start_at=datetime.fromisoformat("2026-11-24T14:00:00+09:00")))
    assert plan_warnings(p, 30) == []                                      # 설정 도착 여유 30분 → 13:30 기준
    assert "5분 늦습니다" in plan_warnings(p)[0]                           # 기본 45분 → 13:15 기준
    bad = p.model_copy(update={"outbound_arrive_at": p.outbound_depart_at})
    try:
        plan_warnings(bad)
        raise AssertionError
    except PlanEditError:
        pass
