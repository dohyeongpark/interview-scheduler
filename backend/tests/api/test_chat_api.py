"""/api/chat·/api/chat/stream — 실제 노드 + 녹화 Tool 응답 + 가짜 LLM, TestClient."""
from __future__ import annotations

import dataclasses
import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.repositories import interviews as iv_repo
from app.schemas.extract import IntentOutput, NoticeOutput
from tests.agents.test_agent_e2e import S1, agent_for
from tests.agents.test_analyze import fields, intent, notice, q

S1_TEXT = "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"


def client_for(queues):
    agent, _ = agent_for(queues)
    return TestClient(create_app(agent.settings, agent=agent, validate=False)), agent


def test_s1_chat_json():
    c, agent = client_for(S1())
    with c:
        r = c.post("/api/chat", json={"message": S1_TEXT})
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "plan" and body["session_id"].startswith("s_") and body["run_id"].startswith("r_")
    assert body["route_options"][0]["kind"] == "SAME_DAY" and "detail" not in body["route_options"][0]
    assert body["response"]["recommended"]["outbound"]["service"] == "KTX 392 10:20발"
    assert [s["node"] for s in body["steps"]] == ["analyze", "analyze_post", "plan", "execute", "judge", "respond"]
    assert body["replan_points"] == [] and body["notice_input"] is None
    iv = iv_repo.get_interview(body["interview_id"], agent.settings.db_path)
    assert iv["status"] == "DRAFT" and iv["start_at"] == "2026-11-24T14:00:00+09:00"     # 맥락 면접 → DB 초안


def test_followup_keeps_same_interview_id():
    q1 = S1()
    q1[IntentOutput].append(intent("SMALL_TALK"))
    c, agent = client_for(q1)
    with c:
        first = c.post("/api/chat", json={"message": S1_TEXT}).json()
        second = c.post("/api/chat", json={"session_id": first["session_id"], "message": "고마워"}).json()
    assert second["interview_id"] == first["interview_id"]
    assert len(iv_repo.list_interviews(first["session_id"], agent.settings.db_path)) == 1   # 중복 생성 없음
    state = agent.graph.get_state({"configurable": {"thread_id": first["session_id"]}}).values
    assert state["interview"]["id"] == first["interview_id"]


def test_multipart_text_attachment_asks_time():
    queues = {IntentOutput: [intent("PARSE_NOTICE")],
              NoticeOutput: [notice(interview=fields(company=q("가나전자"), date=q("2026-11-24", "11월 24일"),
                                                     address=q("서울 강남구 테헤란로 212")))]}
    c, _ = client_for(queues)
    txt = "[가나전자] 1차 면접 안내\n일자: 11월 24일\n장소: 서울 강남구 테헤란로 212".encode("utf-8")
    with c:
        r = c.post("/api/chat", data={"message": "이 메일 봐줘"}, files=[("files", ("notice.txt", txt, "text/plain"))])
    body = r.json()
    assert r.status_code == 200 and body["kind"] == "ask" and body["response"]["missing"] == ["interview_time"]
    ni = body["notice_input"]
    assert ni["chars"] > 0 and ni["sources"][0]["kind"] == "text" and "text" not in ni["sources"][0]   # 본문 없음
    assert body["interview_id"] is not None


@pytest.mark.parametrize("files, status, code", [
    ([("files", (f"{i}.txt", b"x", "text/plain")) for i in range(5)], 422, "TOO_MANY_FILES"),
    ([("files", ("a.pdf", b"%PDF-1.7 ...", "application/pdf"))], 415, "UNSUPPORTED_TYPE"),
    ([("files", ("a.txt", b"", "text/plain"))], 422, "EMPTY_INPUT"),
])
def test_attachment_errors(files, status, code):
    c, _ = client_for({})
    with c:
        r = c.post("/api/chat", data={"message": "봐줘"}, files=files)
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert set(r.json()["error"]) <= {"code", "message", "filename"}


@pytest.mark.parametrize("kwargs", [{"json": {"message": ""}}, {"json": {"msg": "x"}},
                                    {"content": b"not json", "headers": {"content-type": "application/json"}},
                                    {"data": {"session_id": "s"}, "files": [("files", ("a.txt", b"x", "text/plain"))]}])
def test_bad_requests(kwargs):
    c, _ = client_for({})
    with c:
        r = c.post("/api/chat", **kwargs)
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_INPUT"


def test_unexpected_error_hides_details():
    c, agent = client_for({})

    def boom(*a, **k):
        raise RuntimeError("LLM_API_KEY=KEYVALUE stack")
    agent.turn = boom
    with TestClient(create_app(agent.settings, agent=agent, validate=False), raise_server_exceptions=False) as c:
        r = c.post("/api/chat", json={"message": "안녕"})
    assert r.status_code == 500 and r.json() == {"error": {"code": "INTERNAL_ERROR",
                                                           "message": "서버에서 문제가 생겼습니다. 잠시 후 다시 시도해 주세요."}}
    assert "KEYVALUE" not in r.text and "Traceback" not in r.text


def test_stream_sse():
    c, _ = client_for(S1())
    with c, c.stream("GET", "/api/chat/stream", params={"message": S1_TEXT}) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        text = "".join(r.iter_text())
    events = [(blk.split("\n")[0][7:], json.loads(blk.split("\n")[1][6:])) for blk in text.strip().split("\n\n")]
    kinds = [k for k, _ in events]
    assert kinds[0] == "session" and kinds[-1] == "answer" and "step" in kinds
    steps = [d for k, d in events if k == "step"]
    assert any(d["type"] == "tool_result" and d["tool"] == "get_timetable" for d in steps)
    assert all("args" not in d for d in steps)                                     # Tool 인자는 싣지 않음
    assert events[-1][1]["kind"] == "plan" and events[-1][1]["session_id"] == events[0][1]["session_id"]


def test_startup_validates_llm_settings(monkeypatch):
    from app.config import ConfigError, get_settings
    bad = dataclasses.replace(get_settings(), llm_api_key="")
    with pytest.raises(ConfigError, match="LLM_API_KEY"):
        with TestClient(create_app(bad)):
            pass


def test_health_and_docs():
    c, _ = client_for({})
    with c:
        assert c.get("/api/health").json() == {"status": "ok"}
        spec = c.get("/openapi.json").json()
    assert "multipart/form-data" in spec["paths"]["/api/chat"]["post"]["requestBody"]["content"]
    assert c.get("/api/nope").json()["error"]["code"] == "NOT_FOUND"
