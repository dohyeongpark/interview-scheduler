"""지난 면접 정리 [결정 2026-11-19]: 면접·연결 계획 일정이 모두 끝나면 면접과 계획을 지운다.
로그·캘린더 일정·메일 처리 기록은 남긴다. 시작 시각이 없는 면접은 지우지 않는다."""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import TZ
from app.db import connect, init_db
from app.main import create_app
from app.repositories import interviews as iv_repo
from app.repositories import plans as plan_repo
from app.repositories.mails import get_mail, record_mail
from tests.test_repositories import S1_IV, s1_options  # noqa: F401 — fixture


def k(s: str) -> datetime:
    return datetime.fromisoformat(f"2026-11-{s}").replace(tzinfo=TZ)


@pytest.fixture
def db(tmp_path):
    return init_db(tmp_path / "t.db")


def ids(db):
    return [i["id"] for i in iv_repo.list_interviews(None, db)]


def test_finished_at_rules():
    assert iv_repo.finished_at({"start_at": None}, []) is None
    assert iv_repo.finished_at({"start_at": "2026-11-24T14:00:00+09:00"}, []) == k("24T14:00")          # 종료 미확인
    assert iv_repo.finished_at(S1_IV, []) == k("24T15:00")
    late = [{"outbound_arrive_at": "2026-11-24T12:40:00+09:00", "return_arrive_at": "2026-11-25T05:04:00+09:00"}]
    assert iv_repo.finished_at(S1_IV, late) == k("25T05:04")                                            # 귀가 도착까지


def test_interview_kept_until_return_arrives(db, s1_options):  # noqa: F811
    iid = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    pid = plan_repo.create_plan_from_option(iid, s1_options["SAME_DAY"], db)    # 귀가 도착 18:05
    assert iv_repo.purge_past_interviews(k("24T15:30"), db) == []               # 면접은 끝났지만 귀갓길
    assert iv_repo.purge_past_interviews(k("24T18:04"), db) == [] and ids(db) == [iid]
    assert iv_repo.purge_past_interviews(k("24T18:05"), db) == [iid]
    assert ids(db) == [] and plan_repo.get_plan(pid, db) is None


def test_only_past_ones_go_and_other_records_stay(db):
    past = iv_repo.create_interview("s_1", {**S1_IV, "start_at": "2026-11-10T10:00:00+09:00",
                                            "end_at": "2026-11-10T11:00:00+09:00"}, message_id="m1", db_path=db)
    future = iv_repo.create_interview("s_1", S1_IV, db_path=db)
    no_time = iv_repo.create_interview("s_1", {"company": "시각 모름"}, status="DRAFT", db_path=db)
    record_mail("m1", "t1", "2026-11-01T09:00:00+09:00", "interview_confirmed", db_path=db)
    conn = connect(db)
    conn.execute("INSERT INTO execution_logs (session_id, run_id, seq, ts, type) VALUES ('s_1', 'r_1', 1, 'x', 'node_start')")
    conn.commit(); conn.close()

    assert iv_repo.purge_past_interviews(k("19T12:00"), db) == [past]
    assert ids(db) == [future, no_time]
    assert get_mail("m1", db) is not None                                         # 같은 메일을 다시 처리하지 않게
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM execution_logs").fetchone()[0] == 1
    assert iv_repo.purge_past_interviews(k("19T12:00"), db) == []                 # 두 번째는 할 일 없음


def test_app_purges_on_startup_only_when_enabled(db):
    from tests.agents.test_agent_e2e import agent_for
    import dataclasses
    agent, _ = agent_for({})
    agent.settings = dataclasses.replace(agent.settings, db_path=db)
    old = iv_repo.create_interview("s_1", {**S1_IV, "start_at": "2020-01-01T10:00:00+09:00",
                                           "end_at": "2020-01-01T11:00:00+09:00"}, db_path=db)
    with TestClient(create_app(agent.settings, agent=agent, validate=False)):
        assert ids(db) == [old]                                                   # agent 를 넣은 앱은 기본으로 안 함
    with TestClient(create_app(agent.settings, agent=agent, validate=False, purge=True)) as c:
        assert ids(db) == []
        assert c.get(f"/api/interviews/{old}").status_code == 404


# ---- 지난 일정을 붙여 넣으면 되묻기 ----

def past_queues(*then):
    from app.schemas.extract import IntentOutput
    from tests.agents.test_agent_e2e import IV, ORIGIN
    from tests.agents.test_analyze import cons, fields, intent, q
    iv = {**IV, "date": q("2026-11-10", "11월 10일")}
    first = intent(interview=fields(**iv, start_time=q("14:00", "오후 2시"), end_time=q("15:00", "15시 종료")),
                   origin=ORIGIN, constraints=cons(budget_krw=120000))
    return {IntentOutput: [first, *then]}


def test_missing_for_past():
    from app.agents.nodes.analyze import is_past, missing_for
    iv = {"start_at": "2026-11-10T14:00:00+09:00"}
    assert is_past(iv, k("19T00:00")) and not is_past(iv, k("10T13:59")) and not is_past({}, k("19T00:00"))
    assert missing_for("PLAN_ROUTE", None, iv, None, [], k("19T00:00")) == ["interview_past"]   # 출발지보다 먼저
    assert missing_for("PLAN_ROUTE", None, iv, None, [], k("10T13:00")) == ["interview_location", "origin"]
    assert missing_for("SMALL_TALK", None, iv, None, [], k("19T00:00")) == []


def test_past_date_asks_without_tools_and_not_saved(tmp_path):
    from app.schemas.extract import IntentOutput
    from tests.agents.test_agent_e2e import agent_for, nodes
    from tests.agents.test_analyze import fields, intent, q
    fix = intent("PLAN_ROUTE", interview=fields(date=q("2026-11-24", "11월 24일")))
    agent, events = agent_for(past_queues(fix))
    c = TestClient(create_app(agent.settings, agent=agent, validate=False))
    with c:
        r = c.post("/api/chat", json={"message": "11월 10일 오후 2시 서울 강남구 테헤란로 212 면접, 반월당역 출발"}).json()
        assert r["kind"] == "ask" and r["response"]["missing"] == ["interview_past"]
        assert "2026년 11/10(화) 14:00은 이미 지났습니다" in r["answer"]
        assert r["interview_id"] is None and r["route_options"] == []
        assert "execute" not in nodes(events)                                   # 도구를 부르지 않음
        before = len(iv_repo.list_interviews(r["session_id"], agent.settings.db_path))
        assert before == 0                                                      # DB 에 저장 안 함

        r2 = c.post("/api/chat", json={"session_id": r["session_id"], "message": "아 24일이야"}).json()
        assert r2["kind"] == "plan" and r2["interview_id"]                      # 고친 날짜로 동선·저장
        assert iv_repo.get_interview(r2["interview_id"], agent.settings.db_path)["start_at"] == "2026-11-24T14:00:00+09:00"
