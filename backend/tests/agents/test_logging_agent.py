"""로깅 서브 Agent (SPEC §6.2, FR-13) + 실행 로그 조회·삭제 (FR-14)."""
from __future__ import annotations

import logging
import sys

import pytest

from app.agents import logging_agent as LA
from app.agents.logging_agent import LoggingAgent
from app.db import init_db
from app.events import EventBus, RunEmitter
from app.repositories.logs import delete_session_logs, list_session_logs


@pytest.fixture
def path(tmp_path):
    return init_db(tmp_path / "logs.db")


def wired(path):
    bus = EventBus()
    agent = LoggingAgent(path)
    agent.attach(bus)
    return bus, agent


def test_saves_events_in_order(path):
    bus, agent = wired(path)
    em = RunEmitter(bus, "s_1")
    em.node_start("analyze")
    em.node_end("analyze", intent="PLAN_ROUTE", reason="동선 질문")
    em.tool_call("execute", "geocode_place", {"query": "반월당역"}, task_id="t1")
    rows = list_session_logs("s_1", db_path=path)
    assert [(r["seq"], r["type"], r["node"]) for r in rows] == [
        (1, "node_start", "analyze"), (2, "node_end", "analyze"), (3, "tool_call", "execute")]
    assert rows[1]["payload"] == {"intent": "PLAN_ROUTE", "reason": "동선 질문"}   # 한글 그대로 JSON
    assert rows[0]["run_id"] == em.run_id and rows[0]["ts"].endswith("+09:00")
    assert agent.saved == 3 and agent.failed == 0


def test_sessions_and_runs_separated(path):
    bus, _ = wired(path)
    a1, a2, b = RunEmitter(bus, "s_a"), RunEmitter(bus, "s_a"), RunEmitter(bus, "s_b")
    a1.node_start("analyze"); b.node_start("analyze"); a2.node_start("analyze"); a1.node_end("analyze")
    assert [(r["run_id"], r["seq"]) for r in list_session_logs("s_a", db_path=path)] == [
        (a1.run_id, 1), (a2.run_id, 1), (a1.run_id, 2)]                         # 발생 순서
    assert [r["seq"] for r in list_session_logs("s_a", a1.run_id, db_path=path)] == [1, 2]
    assert len(list_session_logs("s_b", db_path=path)) == 1


def test_duplicate_event_ignored(path):
    agent = LoggingAgent(path)
    ev = RunEmitter(None, "s_1").node_start("plan")
    agent.handle(ev); agent.handle(ev)
    assert len(list_session_logs("s_1", db_path=path)) == 1 and agent.failed == 0


def test_save_failure_does_not_break_flow(tmp_path, caplog):
    bus = EventBus()
    agent = LoggingAgent(tmp_path / "no_schema.db")   # 테이블이 없는 DB → INSERT 실패
    agent.attach(bus)
    with caplog.at_level(logging.WARNING):
        ev = RunEmitter(bus, "s_1").node_start("analyze", note="KEYVALUE")
    assert ev.seq == 1 and agent.failed == 1 and agent.saved == 0
    assert "OperationalError" in caplog.text and "KEYVALUE" not in caplog.text


def test_other_subscribers_unaffected_by_logging_failure(tmp_path):
    bus = EventBus()
    LoggingAgent(tmp_path / "no_schema.db").attach(bus)
    got = []
    bus.subscribe(got.append)
    RunEmitter(bus, "s_1").node_start("analyze")
    assert len(got) == 1


def test_large_payload_stored_as_summary(path, monkeypatch):
    monkeypatch.setattr(LA, "MAX_PAYLOAD_BYTES", 100)
    bus, _ = wired(path)
    RunEmitter(bus, "s_1").node_end("plan", task_list=[{"task_id": f"t{i}"} for i in range(50)], plan_reason="x")
    [row] = list_session_logs("s_1", db_path=path)
    assert row["payload"]["truncated"] is True and row["payload"]["keys"] == ["plan_reason", "task_list"]


def test_secrets_never_reach_db(path):
    bus, _ = wired(path)
    RunEmitter(bus, "s_1").tool_call("execute", "geocode_place", {"query": "강남", "api_key": "KEYVALUE"})
    raw = path.read_bytes()
    assert b"KEYVALUE" not in raw
    assert list_session_logs("s_1", db_path=path)[0]["payload"]["args"]["api_key"] == "***"


def test_logs_append_only_and_session_delete(path):
    import sqlite3

    from app.db import connect
    bus, _ = wired(path)
    RunEmitter(bus, "s_1").node_start("analyze"); RunEmitter(bus, "s_2").node_start("analyze")
    conn = connect(path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE execution_logs SET node = 'x'")   # 트리거가 수정을 막음
    conn.close()
    assert delete_session_logs("s_1", db_path=path) == 1
    assert list_session_logs("s_1", db_path=path) == [] and len(list_session_logs("s_2", db_path=path)) == 1


def test_default_db_path_from_settings(tmp_path):
    init_db()                                    # conftest 가 DB_PATH 를 임시 파일로 바꿔 둠
    bus = EventBus()
    LoggingAgent().attach(bus)
    RunEmitter(bus, "s_1").node_start("analyze")
    assert len(list_session_logs("s_1")) == 1


def test_logging_agent_uses_no_llm():
    import subprocess
    from pathlib import Path

    code = ("import sys, app.agents.logging_agent\n"
            "print([m for m in sys.modules if m.split('.')[0] in ('langchain','langchain_core','langchain_openai','openai')"
            " or m == 'app.agents.llm'])")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
