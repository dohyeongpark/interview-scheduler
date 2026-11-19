"""/api/logs — 세션 목록, 순서대로 이벤트, 세션 삭제 (FR-14). 수정 API 없음."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.extract import IntentOutput
from tests.agents.test_agent_e2e import S1, agent_for
from tests.agents.test_analyze import intent
from tests.api.test_chat_api import S1_TEXT


def setup(queues):
    agent, _ = agent_for(queues)
    return TestClient(create_app(agent.settings, agent=agent, validate=False))


def test_s1_then_logs_then_delete():
    qs = S1()
    qs[IntentOutput].append(intent("SMALL_TALK"))
    c = setup(qs)
    with c:
        first = c.post("/api/chat", json={"message": S1_TEXT}).json()
        sid = first["session_id"]
        second = c.post("/api/chat", json={"session_id": sid, "message": "고마워"}).json()

        [row] = [s for s in c.get("/api/logs").json() if s["session_id"] == sid]
        assert row["runs"] == 2 and row["errors"] == 0 and row["replans"] == 0 and row["events"] > 20

        body = c.get(f"/api/logs/{sid}").json()
        assert body["runs"] == [first["run_id"], second["run_id"]]
        ev = body["events"]
        assert ev[0]["type"] == "node_start" and ev[0]["node"] == "analyze"
        assert [e["seq"] for e in ev if e["run_id"] == first["run_id"]] == list(
            range(1, sum(e["run_id"] == first["run_id"] for e in ev) + 1))
        calls = [e for e in ev if e["type"] == "tool_call"]
        assert calls and calls[0]["payload"]["tool"] == "geocode_place"
        assert "KEYVALUE" not in str(ev)

        only = c.get(f"/api/logs/{sid}", params={"run_id": second["run_id"]}).json()
        assert only["runs"] == [second["run_id"]] and all(e["run_id"] == second["run_id"] for e in only["events"])

        assert c.delete(f"/api/logs/{sid}").status_code == 204
        assert c.get(f"/api/logs/{sid}").status_code == 404
        assert c.delete(f"/api/logs/{sid}").status_code == 404
        assert sid not in [s["session_id"] for s in c.get("/api/logs").json()]


def test_no_update_routes():
    c = setup({})
    with c:
        spec = c.get("/openapi.json").json()["paths"]
        assert set(spec["/api/logs/{session_id}"]) == {"get", "delete"}
        assert set(spec["/api/logs"]) == {"get"}
        assert c.patch("/api/logs/s_x", json={}).status_code == 405
        assert c.put("/api/logs/s_x", json={}).json()["error"]["code"] == "METHOD_NOT_ALLOWED"
