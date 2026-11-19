"""/api/interviews — 확인·수정, 변경 안내 반영 (SPEC §2.6, S7)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.repositories import plans as plan_repo
from app.schemas.extract import IntentOutput, NoticeOutput
from tests.agents.test_agent_e2e import S1, agent_for
from tests.agents.test_analyze import fields, intent, notice, q
from tests.api.test_chat_api import S1_TEXT

CHANGE = "[가나전자] 면접 시간이 오후 4시로 변경되었습니다."


def setup(queues):
    agent, _ = agent_for(queues)
    return TestClient(create_app(agent.settings, agent=agent, validate=False)), agent


def s7_queues():
    qs = S1()
    qs[IntentOutput].append(intent("PARSE_NOTICE"))
    qs[NoticeOutput] = [notice("change_notice", interview=fields(company=q("가나전자"), start_time=q("16:00", "오후 4시")),
                               changed=["start_time"])]
    return qs


def test_s7_confirm_save_book_then_apply_change():
    c, agent = setup(s7_queues())
    with c:
        chat = c.post("/api/chat", json={"message": S1_TEXT}).json()
        sid, iid = chat["session_id"], chat["interview_id"]
        r = c.patch(f"/api/interviews/{iid}", json={"company": "가나전자", "confirm": True, "session_id": sid})
        assert r.status_code == 200 and r.json()["interview"]["status"] == "CONFIRMED"
        assert r.json()["affected_plans"] == [] and r.json()["replan_suggested"] is False

        plan = c.post("/api/plans", json={"session_id": sid, "interview_id": iid,
                                          "route_option_id": chat["route_options"][0]["option_id"]}).json()["plan"]
        c.patch(f"/api/plans/{plan['id']}", json={"outbound_status": "BOOKED"})

        notice_turn = c.post("/api/chat", json={"session_id": sid, "message": "변경 안내 왔어", "notice_text": CHANGE}).json()
        assert notice_turn["kind"] == "change"
        assert notice_turn["response"]["changes"][0]["new"] == "2026-11-24T16:00:00+09:00"
        assert "승차권은 변경·취소가 필요합니다" in notice_turn["answer"]
        assert c.get(f"/api/interviews/{iid}").json()["start_at"] == "2026-11-24T14:00:00+09:00"   # 확인 전엔 그대로

        r = c.patch(f"/api/interviews/{iid}", json={"session_id": sid, "apply_change": True})
        out = r.json()
        assert r.status_code == 200 and out["interview"]["start_at"] == "2026-11-24T16:00:00+09:00"
        assert out["interview"]["change_history"][-1]["source"] == "CHANGE_NOTICE"
        assert out["affected_plans"] == [{"id": plan["id"], "booked": ["가는 편"]}] and out["replan_suggested"]
        assert "변경·취소가 필요합니다" in out["warnings"][0]
        assert plan_repo.get_plan(plan["id"], agent.settings.db_path).needs_review is True

        state = agent.graph.get_state({"configurable": {"thread_id": sid}}).values
        assert state["interview"]["start_at"] == "2026-11-24T16:00:00+09:00" and state["change_proposal"] is None
        again = c.patch(f"/api/interviews/{iid}", json={"session_id": sid, "apply_change": True})
        assert again.status_code == 404 and again.json()["error"]["code"] == "PROPOSAL_NOT_FOUND"   # 두 번 반영 안 함


def test_edit_draft_syncs_context():
    c, agent = setup(S1())
    with c:
        chat = c.post("/api/chat", json={"message": S1_TEXT}).json()
        sid, iid = chat["session_id"], chat["interview_id"]
        r = c.patch(f"/api/interviews/{iid}", json={"end_at": "2026-11-24T15:30:00+09:00", "session_id": sid})
        assert r.json()["interview"]["end_at"] == "2026-11-24T15:30:00+09:00"
        assert r.json()["interview"]["status"] == "DRAFT" and r.json()["interview"]["change_history"] == []
        state = agent.graph.get_state({"configurable": {"thread_id": sid}}).values
        assert state["interview"]["end_at"] == "2026-11-24T15:30:00+09:00" and state["interview"]["id"] == iid
        assert [i["id"] for i in c.get("/api/interviews", params={"session_id": sid}).json()] == [iid]


def test_patch_errors():
    c, _ = setup(S1())
    with c:
        chat = c.post("/api/chat", json={"message": S1_TEXT}).json()
        iid = chat["interview_id"]
        assert c.patch("/api/interviews/999", json={"confirm": True}).status_code == 404
        assert c.get("/api/interviews/999").json()["error"]["code"] == "NOT_FOUND"
        r = c.patch(f"/api/interviews/{iid}", json={})
        assert r.status_code == 422 and r.json()["error"]["message"] == "바꿀 항목이 없습니다."
        assert c.patch(f"/api/interviews/{iid}", json={"status": "CONFIRMED"}).status_code == 422     # extra 금지
        r = c.patch(f"/api/interviews/{iid}", json={"end_at": "2026-11-24T13:00:00+09:00"})
        assert r.json()["error"]["code"] == "INVALID_TIME"
        r = c.patch(f"/api/interviews/{iid}", json={"apply_change": True})
        assert r.status_code == 422 and "session_id" in r.json()["error"]["message"]
        r = c.patch(f"/api/interviews/{iid}", json={"apply_change": True, "session_id": chat["session_id"]})
        assert r.json()["error"]["code"] == "PROPOSAL_NOT_FOUND"


def test_context_of_other_interview_not_touched():
    qs = S1()
    qs[IntentOutput].append(qs[IntentOutput][0])
    c, agent = setup(qs)
    with c:
        a = c.post("/api/chat", json={"message": S1_TEXT}).json()
        b = c.post("/api/chat", json={"message": S1_TEXT}).json()
        c.patch(f"/api/interviews/{a['interview_id']}", json={"company": "바뀐회사", "session_id": b["session_id"]})
        state = agent.graph.get_state({"configurable": {"thread_id": b["session_id"]}}).values
        assert state["interview"]["id"] == b["interview_id"] and state["interview"].get("company") != "바뀐회사"
