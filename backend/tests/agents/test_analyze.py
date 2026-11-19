"""analyze 노드 (SPEC §2.2, §2.3, PLAN §1.1) — 가짜 LLM 으로 검사 (실제 LLM 호출 없음)."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.main_graph import AgentContext, Nodes, build_graph, run_turn, turn_reset
from app.agents.nodes.analyze import analyze, interview_from_fields, merge_constraints
from app.events import EventBus, EventType, RunEmitter
from app.schemas.extract import ConstraintUpdate, IntentOutput, InterviewFields, NoticeOutput, Quoted

TODAY = date(2026, 11, 19)
HOME = {"query": "대구 중구 반월당역", "source": "settings"}


# ---- 가짜 LLM ----

class FakeLLM:
    """with_structured_output(...).invoke(...) 를 흉내. 응답은 스키마별 큐에서 꺼낸다.

    큐 원소: 모델 인스턴스(정상) / "bad"(파싱 실패) / 예외 인스턴스(던짐)
    """

    def __init__(self, task: str, queues: dict[type, list[Any]], log: list):
        self.task, self.queues, self.log = task, queues, log

    def with_structured_output(self, schema, method, include_raw, **kw):
        assert include_raw is True
        llm = self

        class Runner:
            def invoke(self, messages):
                llm.log.append((llm.task, schema.__name__, method, messages))
                item = llm.queues[schema].pop(0)
                if isinstance(item, Exception):
                    raise item
                if item == "bad":
                    return {"raw": None, "parsed": None, "parsing_error": ValueError("schema mismatch")}
                return {"raw": None, "parsed": item, "parsing_error": None}
        return Runner()


def q(value=None, quote=None) -> Quoted:
    return Quoted(value=value, source_quote=quote if quote is not None else value)


def fields(**kw) -> InterviewFields:
    base = {k: q() for k in InterviewFields.model_fields}
    base.update(kw)
    return InterviewFields(**base)


def cons(**kw) -> ConstraintUpdate:
    base = {k: None for k in ConstraintUpdate.model_fields}
    base["clear"] = []
    base.update(kw)
    return ConstraintUpdate(**base)


def intent(name="PLAN_ROUTE", interview=None, origin=None, constraints=None, reason="테스트") -> IntentOutput:
    return IntentOutput(intent=name, reason=reason, interview=interview or fields(), origin=origin or q(),
                        constraints=constraints or cons())


def notice(category="interview_confirmed", interview=None, changed=None, items=None) -> NoticeOutput:
    return NoticeOutput(category=category, reason="테스트", interview=interview or fields(),
                        changed_fields=changed or [], dress_code=q(), items_to_bring=items or [], notes=q())


def run_analyze(state: dict, chat: list, extract: list | None = None, home=HOME):
    log: list = []
    queues = {IntentOutput: list(chat), NoticeOutput: list(extract or [])}
    events: list = []
    bus = EventBus()
    bus.subscribe(events.append)
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), extra={
        "llm_factory": lambda task: FakeLLM(task, queues, log), "today": TODAY, "home_loader": lambda: home})
    st = {**turn_reset(state.pop("user_input", "")), **state}
    out = analyze(st, SimpleNamespace(context=ctx))
    return out, log, events


def decisions(events):
    return [e.payload["decision"] for e in events if e.type is EventType.LLM_DECISION]


# ---- S1: 대화로 면접 정보·조건을 말함 ----

S1_TEXT = "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"


def test_s1_plan_route_extracts_interview_origin_budget():
    out, log, events = run_analyze({"user_input": S1_TEXT}, [intent(
        interview=fields(date=q("2026-11-24", "11월 24일"), start_time=q("14:00", "오후 2시"),
                         end_time=q("15:00", "15시 종료"), address=q("서울 강남구 테헤란로 212")),
        origin=q("반월당역", "반월당역 출발"), constraints=cons(budget_krw=120000))])
    assert out["intent"] == "PLAN_ROUTE" and out["missing"] == [] and out["respond_only"] is False
    iv = out["interview"]
    assert iv["start_at"] == "2026-11-24T14:00:00+09:00" and iv["end_at"] == "2026-11-24T15:00:00+09:00"
    assert iv["address"] == "서울 강남구 테헤란로 212" and iv["source"] == "CHAT"
    assert iv["source_quotes"]["start_at"] == "오후 2시" and iv["unverified_quotes"] == []
    assert out["origin"] == {"query": "반월당역", "source": "chat", "source_quote": "반월당역 출발"}
    assert out["constraints"] == {"budget_krw": 120000}
    assert [x[0] for x in log] == ["chat"]                    # 안내 원문이 없으면 EXTRACT_MODEL 호출 안 함
    assert log[0][2] == "json_schema"
    assert "2026-11-19(목)" in log[0][3][0][1]                # 오늘 날짜를 프롬프트에 넣음
    assert decisions(events) == ["의도"]


# ---- S5: 잡담 ----

def test_s5_small_talk_one_chat_call():
    out, log, _ = run_analyze({"user_input": "안녕, 이거 어떻게 써?"}, [intent("SMALL_TALK")])
    assert out["intent"] == "SMALL_TALK" and out["missing"] == [] and len(log) == 1


# ---- S6: 시각 없는 안내 붙여넣기 ----

NOTICE = "[가나전자] 면접 안내\n일시: 11월 24일\n장소: 서울 강남구 테헤란로 212 3층\n준비물: 신분증"


def test_s6_notice_without_time_asks_time():
    out, log, events = run_analyze(
        {"user_input": "이 메일 봐줘", "notice_text": NOTICE},
        [intent("PARSE_NOTICE")],
        [notice(interview=fields(company=q("가나전자"), date=q("2026-11-24", "11월 24일"),
                                 address=q("서울 강남구 테헤란로 212 3층")), items=["신분증"])])
    assert out["intent"] == "PARSE_NOTICE" and out["notice_type"] == "CONFIRMED"
    assert out["missing"] == ["interview_time"]                # Tool 호출 전 면접 시각 질문
    assert [x[0] for x in log] == ["chat", "extract"]
    assert log[1][3][1][1] == NOTICE                           # 원문 전체를 EXTRACT_MODEL 에 넘김
    draft = out["notice"]["draft"]
    assert draft["source"] == "PASTE" and draft["status"] == "DRAFT" and draft["items_to_bring"] == ["신분증"]
    assert out["interview"] == draft
    assert decisions(events) == ["의도", "안내 분류"]
    assert NOTICE not in str([e.payload for e in events])     # 이벤트에 원문을 싣지 않음


def test_pasted_notice_in_user_input_is_extracted():
    text = NOTICE + "\n시간: 오후 2시"
    out, log, _ = run_analyze({"user_input": text}, [intent("PARSE_NOTICE")],
                              [notice(interview=fields(date=q("2026-11-24", "11월 24일"), start_time=q("14:00", "오후 2시"),
                                                       address=q("서울 강남구 테헤란로 212 3층")))])
    assert log[1][3][1][1] == text and out["missing"] == []    # 출발지는 PARSE_NOTICE 에서 묻지 않음
    assert out["interview"]["start_at"] == "2026-11-24T14:00:00+09:00"


@pytest.mark.parametrize("category, missing, respond_only", [
    ("unknown", ["notice_uncertain"], False),        # "면접 안내인가요?" 질문
    ("ad_newsletter", [], True),                      # 무시 → Tool 없이 답
    ("rejection_or_result", [], True),
    ("schedule_request", [], True),                   # 알리기만
])
def test_notice_categories(category, missing, respond_only):
    out, _, _ = run_analyze({"user_input": "메일", "notice_text": "광고입니다"}, [intent("PARSE_NOTICE")],
                            [notice(category)])
    assert out["missing"] == missing and out["respond_only"] is respond_only


def test_change_notice_keeps_current_interview():
    current = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00", "address": "테헤란로 212"}
    out, _, _ = run_analyze(
        {"user_input": "변경 안내 왔어", "notice_text": "면접 시간이 오후 4시로 변경되었습니다", "interview": current},
        [intent("PARSE_NOTICE")],
        [notice("change_notice", interview=fields(start_time=q("16:00", "오후 4시")), changed=["start_time"])])
    assert out["notice_type"] == "CHANGE_NOTICE" and out["missing"] == []
    assert out["interview"] == current                          # 갱신은 analyze_post 가 기존 면접을 찾은 뒤
    assert out["notice"]["changed_fields"] == ["start_time"]


# ---- 재시도·실패 ----

def test_schema_mismatch_retries_once_with_function_calling():
    out, log, events = run_analyze({"user_input": "안녕"}, ["bad", intent("SMALL_TALK")])
    assert out["intent"] == "SMALL_TALK"
    assert [x[2] for x in log] == ["json_schema", "function_calling"]
    assert decisions(events) == ["재시도", "의도"]


def test_schema_rejection_error_also_retries():
    class BadRequestError(Exception):
        pass
    out, log, _ = run_analyze({"user_input": "안녕"}, [BadRequestError("strict"), intent("SMALL_TALK")])
    assert out["intent"] == "SMALL_TALK" and len(log) == 2


def test_two_failures_ask_user():
    out, log, events = run_analyze({"user_input": "안녕"}, ["bad", "bad"])
    assert out["missing"] == ["llm_unparsed"] and out["respond_only"] is True and out["intent"] is None
    assert decisions(events) == ["재시도", "사용자 확인"]


def test_extract_failure_asks_user():
    out, _, _ = run_analyze({"user_input": "메일", "notice_text": NOTICE}, [intent("PARSE_NOTICE")], ["bad", "bad"])
    assert out["missing"] == ["llm_unparsed"] and out["intent"] == "PARSE_NOTICE"


def test_network_error_is_not_retried():
    with pytest.raises(ConnectionError):
        run_analyze({"user_input": "안녕"}, [ConnectionError("down"), intent("SMALL_TALK")])


# ---- ADJUST·맥락 ----

MEMORY = {"interview": {"company": "가나전자", "start_at": "2026-11-24T09:00:00+09:00", "address": "테헤란로 212",
                        "source_quotes": {}, "unverified_quotes": []},
          "constraints": {"earliest_departure": "07:30", "budget_krw": 150000},
          "origin": {"query": "반월당역", "source": "chat"}, "last_recommendation": {"option_id": "x"}}


def test_adjust_changes_only_mentioned_constraint():
    out, log, _ = run_analyze({"user_input": "전날 가긴 싫어", **MEMORY},
                              [intent("ADJUST", constraints=cons(allow_overnight=False))])
    assert out["intent"] == "ADJUST" and out["missing"] == []
    assert out["constraints"] == {"earliest_departure": "07:30", "budget_krw": 150000, "allow_overnight": False}
    assert out["interview"] == MEMORY["interview"] and out["origin"] == MEMORY["origin"]
    system = log[0][3][0][1]
    assert "현재 제약" in system and "ADJUST" in system           # 맥락을 프롬프트에 넣음


def test_clear_and_rejected_constraints():
    current = {"budget_krw": 150000, "earliest_departure": "07:30"}
    c, rejected = merge_constraints(current, cons(clear=["budget_krw"], arrival_buffer_min=90,
                                                  earliest_departure="25:00", max_transfers=1))
    assert c == {"budget_krw": None, "earliest_departure": "07:30", "max_transfers": 1}   # 지운 예산은 None (설정 예산 무시)
    assert rejected == ["arrival_buffer_min", "earliest_departure"]


def test_rejected_constraint_logged():
    _, _, events = run_analyze({"user_input": "10분 전 도착"},
                               [intent("SMALL_TALK", constraints=cons(arrival_buffer_min=10))])
    assert "거부된 제약" in decisions(events)


def test_chat_updates_time_of_existing_interview():
    out, _, _ = run_analyze({"user_input": "면접 오후 4시로 바뀌었어", **MEMORY},
                            [intent("ADJUST", interview=fields(start_time=q("16:00", "오후 4시")))])
    assert out["interview"]["start_at"] == "2026-11-24T16:00:00+09:00"      # 날짜는 기존 면접 날짜
    assert out["interview"]["company"] == "가나전자"


# ---- 출발지·되묻기 ----

def test_origin_from_settings_when_not_said():
    out, _, _ = run_analyze({"user_input": S1_TEXT}, [intent(
        interview=fields(date=q("2026-11-24", "11월 24일"), start_time=q("14:00", "오후 2시"),
                         address=q("서울 강남구 테헤란로 212")))])
    assert out["origin"] == HOME and out["missing"] == []


def test_missing_origin_location_and_time():
    out, _, _ = run_analyze({"user_input": "어떻게 가?"}, [intent()], home=None)
    assert out["missing"] == ["interview_time", "interview_location", "origin"]


def test_time_without_date_asks_date():
    out, _, _ = run_analyze({"user_input": "오후 2시 테헤란로 212 면접"}, [intent(
        interview=fields(start_time=q("14:00", "오후 2시"), address=q("테헤란로 212")))])
    assert out["missing"] == ["interview_date"]


# ---- 값 정리 ----

def test_unverified_quote_flagged():
    iv, invalid = interview_from_fields(fields(company=q("가나전자", "주식회사 가나"), date=q("2026-11-24", "11월 24일"),
                                               start_time=q("14:00", "오후  2시")),
                                        "가나전자 면접 11월 24일 오후 2시")
    assert iv["unverified_quotes"] == ["company"]              # 원문에 없는 인용 (공백 차이는 같은 것으로 봄)
    assert invalid == []


@pytest.mark.parametrize("kw, invalid", [
    ({"date": q("11/24"), "start_time": q("14:00")}, ["date"]),
    ({"date": q("2026-11-24"), "start_time": q("25:30")}, ["start_at"]),     # 면접 시각은 24시 미만
    ({"date": q("2026-11-24"), "start_time": q("14:00"), "end_time": q("13:00")}, ["end_at"]),
])
def test_invalid_values_dropped(kw, invalid):
    iv, bad = interview_from_fields(fields(**kw), "")
    assert bad == invalid
    assert "end_at" not in iv


# ---- 그래프 연결 ----

def test_graph_routes_from_real_analyze():
    calls: list[str] = []

    def stub(name):
        def fn(state, runtime):
            calls.append(name)
            return {"answer": "ok"} if name == "respond" else {}
        return fn

    queues = {IntentOutput: [intent("SMALL_TALK"), intent("PARSE_NOTICE")],
              NoticeOutput: [notice(interview=fields(date=q("2026-11-24", "11월 24일")))]}
    extra = {"llm_factory": lambda task: FakeLLM(task, queues, []), "today": TODAY, "home_loader": lambda: HOME}
    graph = build_graph(Nodes(analyze, stub("plan"), stub("execute"), stub("judge"), stub("respond")))
    run_turn(graph, "s_1", "안녕", extra=extra)
    run_turn(graph, "s_1", "메일 봐줘", notice_text=NOTICE, extra=extra)
    assert calls == ["respond", "respond"]                     # S5 plan 미통과, S6 Tool 호출 없이 되묻기
