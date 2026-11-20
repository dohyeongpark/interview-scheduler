"""M3 완료 기준 (PLAN M3) — 실제 노드 6개 + 녹화 Tool 응답(replay) + 가짜 LLM 으로 전체 흐름을 고정한다.

가짜 LLM: analyze 는 시나리오별 IntentOutput/NoticeOutput, plan 은 출력 실패 → 표준 템플릿, respond 는 코드 문장.
실제 LLM 문장 품질은 CLI(GMS 실호출)로 따로 확인한다.
"""
from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from app.agents.agent import build_agent
from app.config import ToolMode, get_settings
from app.db import init_db
from app.events import EventType
from app.repositories.logs import list_session_logs
from app.schemas.extract import IntentOutput, NoticeOutput
from tests.agents.test_analyze import cons, fields, intent, notice, q


class ScriptedLLM:
    def __init__(self, queues):
        self.queues = queues

    def with_structured_output(self, schema, method, include_raw, **kw):
        llm = self

        class R:
            def invoke(self, messages):
                items = llm.queues.get(schema)
                if not items:
                    return {"parsed": None, "parsing_error": ValueError("scripted: 없음")}   # plan → 템플릿 대체
                return {"parsed": items.pop(0), "parsing_error": None}
        return R()


IV = dict(date=q("2026-11-24", "11월 24일"), address=q("서울 강남구 테헤란로 212"))
ORIGIN = q("반월당역", "반월당역")


def agent_for(queues, with_logging=True):
    settings = dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, kakao_rest_api_key="x", odsay_api_key="x")
    init_db(settings.db_path)
    llm = ScriptedLLM(queues)
    a = build_agent(settings, with_logging=with_logging,
                    extra={"llm_factory": lambda task: llm, "today": date(2026, 11, 19), "home_loader": lambda: None,
                           "settings_loader": lambda: None, "no_llm_respond": True})
    events = []
    a.bus.subscribe(events.append)
    return a, events


def S1():
    return {IntentOutput: [intent(interview=fields(**IV, start_time=q("14:00", "오후 2시"), end_time=q("15:00", "15시 종료")),
                                  origin=ORIGIN, constraints=cons(budget_krw=120000))]}


def S2():
    return {IntentOutput: [intent(interview=fields(**IV, start_time=q("09:00", "오전 9시")), origin=ORIGIN,
                                  constraints=cons(earliest_departure="07:30", budget_krw=150000))]}


def S3():
    return {IntentOutput: [intent(interview=fields(**IV, start_time=q("08:00", "오전 8시")), origin=ORIGIN,
                                  constraints=cons(earliest_departure="08:00", allow_overnight=False))]}


def nodes(events):
    return [e.node for e in events if e.type is EventType.NODE_START]


def test_s1_same_day_with_return():
    a, events = agent_for(S1())
    res = a.turn("s_e2e1", "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원")
    r = res.state["response"]
    assert r["kind"] == "plan" and r["recommended"]["kind"] == "SAME_DAY"
    assert r["recommended"]["outbound"]["deadline"] == "13:15"
    assert r["recommended"]["return"]["service"] == "KTX 341 15:51발"
    assert "replan" not in [e.type.value for e in events]
    assert nodes(events) == ["analyze", "analyze_post", "plan", "execute", "judge", "respond"]


def test_s2_replan_then_overnight():
    a, events = agent_for(S2())
    res = a.turn("s_e2e2", "11월 24일 오전 9시 테헤란로 212 면접, 반월당역에서 7시 반 이후 출발, 왕복 예산 15만 원")
    replans = [e for e in events if e.type is EventType.REPLAN]
    assert len(replans) >= 1 and replans[0].payload["strategy"].startswith("전날 이동 안 추가")
    assert not any("MVP 범위 밖" in t or "km" in t for t in replans[0].payload["trigger"])   # 후보 필터 사유 제외
    r = res.state["response"]
    assert r["kind"] == "plan" and r["recommended"]["kind"] == "OVERNIGHT"
    assert any("전날 출발에도 같은 시각" in n for n in r["recommended"]["notes"])
    assert r["recommended"]["budget"]["lodging_cap_krw"] == 69400


def test_s3_stops_with_relax():
    a, events = agent_for(S3())
    res = a.turn("s_e2e3", "11월 24일 오전 8시 테헤란로 212 면접, 반월당역 출발, 당일만, 8시 이후 출발")
    r = res.state["response"]
    assert r["kind"] == "unsatisfied" and any("전날 이동을 허용하면" in x for x in r["relax"])
    assert "booking" not in r and r["candidate_excluded"]                     # 기한은 안이 있을 때만, 후보 필터는 따로
    assert not any("MVP 범위 밖" in x for x in r["excluded"])
    assert r["basis"]["deadline_rule"] == "도착 기준 시각 = 면접 시작 − 도착 여유 45분"
    assert nodes(events)[-2:] == ["plan", "respond"]                         # 새 방법 없음 → 멈춤


def test_s5_small_talk_skips_plan():
    a, events = agent_for({IntentOutput: [intent("SMALL_TALK")]})
    res = a.turn("s_e2e5", "안녕, 이거 어떻게 써?")
    assert nodes(events) == ["analyze", "analyze_post", "respond"] and res.state["response"]["kind"] == "small_talk"


def test_s6_asks_time_without_tools():
    queues = {IntentOutput: [intent("PARSE_NOTICE")],
              NoticeOutput: [notice(interview=fields(company=q("가나전자"), **IV))]}
    a, events = agent_for(queues)
    res = a.turn("s_e2e6", "이 메일 봐줘", "[가나전자] 면접 안내\n일자: 11월 24일\n장소: 서울 강남구 테헤란로 212")
    assert res.state["missing"] == ["interview_time"]
    assert not any(e.type is EventType.TOOL_CALL for e in events) and "plan" not in nodes(events)


def test_logs_saved_and_same_response_without_logging():
    """FR-12: 로깅 Agent 를 구독시키지 않아도 응답이 같다. 구독하면 execution_logs 에 남는다."""
    a, _ = agent_for(S1(), with_logging=True)
    b, _ = agent_for(S1(), with_logging=False)
    ra = a.turn("s_log_on", "S1")
    rb = b.turn("s_log_off", "S1")
    assert ra.answer == rb.answer and ra.state["response"] == rb.state["response"]
    logged = list_session_logs("s_log_on")
    assert logged and logged[0]["type"] == "node_start" and list_session_logs("s_log_off") == []
    assert [x["seq"] for x in logged] == list(range(1, len(logged) + 1))


def test_followup_turn_reuses_context():
    q1 = S1()
    q1[IntentOutput].append(intent("ADJUST", constraints=cons(allow_overnight=False)))
    a, events = agent_for(q1)
    a.turn("s_ctx", "S1")
    events.clear()
    res = a.turn("s_ctx", "전날 가긴 싫어")
    assert res.state["constraints"]["allow_overnight"] is False and res.state["constraints"]["budget_krw"] == 120000
    calls = [e.payload["tool"] for e in events if e.type is EventType.TOOL_CALL]
    assert "geocode_place" not in calls                                        # 좌표는 맥락에서 재사용


def test_save_plan_via_chat_syncs_calendar():
    """대화로 '겹치는 일정은 지우고 추천안으로 저장해줘' / '저렴한 안으로 저장해줘' → 충돌 일정 삭제 + 계획 저장 + 캘린더 동기화."""
    from datetime import datetime
    from app.repositories import plans as plan_repo
    from app.tools.schedule import LocalScheduleStore

    q1 = S1()
    q1[IntentOutput].extend([intent("SAVE_PLAN"), intent("SAVE_PLAN"), intent("SAVE_PLAN")])
    a, events = agent_for(q1)
    store = LocalScheduleStore(a.settings)
    store.add_user_event("SSAFY", "2026-11-24T09:00:00", "2026-11-24T18:00:00")
    store.add_user_event("종일 휴가", "2026-11-24T00:00:00", all_day=True)

    # 1) 동선 추천
    a.turn("s_save", "S1")
    events.clear()

    # 2) 충돌 일정 삭제 + 추천안으로 저장 + 캘린더 자동 동기화
    r1 = a.turn("s_save", "겹치는 일정은 지우고 추천안으로 일정 저장해줄래? 캘린더도 수정해줘.")
    resp1 = r1.state["response"]
    assert nodes(events) == ["analyze", "analyze_post", "respond"]
    assert resp1["kind"] == "saved" and resp1["ok"] is True and resp1["already_saved"] is False
    assert resp1["option_title"] == "당일 이동"
    assert resp1["delete_requested"] is True
    assert [d["title"] for d in resp1["deleted_conflicts"]] == ["SSAFY"]
    assert resp1["calendar_sync"]["synced"] is True and resp1["calendar_sync"]["created"] == 3
    assert resp1["calendar_sync"]["category"] == "면접"
    assert resp1["calendar_sync"]["author"] == "면접 일정 에이전트"
    assert "SSAFY" in r1.answer and "면접" in r1.answer and "면접 일정 에이전트" in r1.answer
    pid1 = resp1["plan_id"]
    assert {e.kind for e in store.list_agent_events(pid1)} == {"interview", "booking_reminder_outbound", "booking_reminder_return"}
    remaining_user = [e.title for e in store.list_events(
        datetime.fromisoformat("2026-11-24T00:00:00+09:00"),
        datetime.fromisoformat("2026-11-25T00:00:00+09:00"),
    ) if not e.created_by_agent]
    assert remaining_user == ["종일 휴가"]

    # 3) 같은 추천안 재요청 → 중복 행 없이 재동기화만
    r2 = a.turn("s_save", "추천안으로 저장해줘")
    assert r2.state["response"]["already_saved"] is True and r2.state["response"]["plan_id"] == pid1
    assert len(plan_repo.list_plans(a.settings.db_path)) == 1

    # 4) 저렴한 안 지정 저장 → BUDGET 안 선택·저장·동기화
    r3 = a.turn("s_save", "저렴한 안으로 저장해줘")
    resp3 = r3.state["response"]
    assert resp3["ok"] is True and resp3["option_title"] == "저렴한 안" and resp3["plan_id"] != pid1
    assert len(plan_repo.list_plans(a.settings.db_path)) == 2
    assert len(store.list_agent_events(resp3["plan_id"])) == 3

    # 5) 직전 추천안이 없는 새 세션 → 안내 후 저장 안 함
    b, _ = agent_for({IntentOutput: [intent("SAVE_PLAN")]})
    r0 = b.turn("s_empty", "추천안으로 저장해줘")
    assert r0.state["response"]["kind"] == "saved" and r0.state["response"]["ok"] is False
    assert "저장할 추천 동선 안이 없습니다" in r0.answer
