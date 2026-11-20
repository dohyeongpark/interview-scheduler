"""respond 노드 (SPEC §5.1, FR-11) — 상황별 response 구조, 코드 문장, LLM 문장의 사실 검사."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app.agents.main_graph import AgentContext, turn_reset
from app.agents.nodes.respond import build_response, render_text, respond, unknown_numbers
from app.events import EventBus, EventType, RunEmitter

TODAY = date(2026, 11, 19)


def st(**kw):
    return {**turn_reset(kw.pop("user_input", "어떻게 가?")), **kw}


class FakeLLM:
    def __init__(self, reply, log):
        self.reply, self.log = reply, log

    def invoke(self, messages):
        self.log.append(messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(content=self.reply)


def run(state, reply=None):
    log, events = [], []
    bus = EventBus()
    bus.subscribe(events.append)
    extra = {"today": TODAY}
    if reply is not None:
        extra["llm_factory"] = lambda task: FakeLLM(reply, log)
    else:
        extra["no_llm_respond"] = True
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), extra=extra)
    return respond(state, SimpleNamespace(context=ctx)), log, events


def decisions(events):
    return [e.payload["decision"] for e in events if e.type is EventType.LLM_DECISION]


# ---- 녹화 S1 전체 (plan 템플릿 → execute → judge → respond) ----

@pytest.fixture(scope="module")
def s1_state():
    from tests.agents.test_judge_node import ctx, round_, state_for
    s, _ = round_(state_for("14:00", "15:00", {"budget_krw": 120000}), ctx())
    return {**s, "interview": {**s["interview"], "company": "가나전자"}}


def test_s1_plan_response(s1_state):
    r = build_response(s1_state, TODAY)
    assert r["kind"] == "plan"
    c = r["recommended"]
    assert c["outbound"] == {"service": "KTX 392 10:20발", "home_depart": "09:56", "venue_arrive": "12:40",
                             "deadline": "13:15", "slack_min": 35, "fare_krw": 37500}
    assert c["return"]["service"] == "KTX 341 15:51발" and c["return"]["home_arrive"] == "18:05"
    assert [lk["leg"] for lk in c["links"]] == ["가는 편", "귀가편"]
    assert [lk["provider"] for lk in c["links"]] == ["KORAIL", "KORAIL"]       # KTX 392·341 → 표시 이름대로 코레일
    assert not any("SRT" in n for n in c["notes"])
    bus = r["others"][0]                                                        # 저렴한 버스 안: 중간 페이지 링크
    assert bus["route"].startswith("EXPRESS_BUS") and all("post_form" not in lk and "go" not in lk for lk in bus["links"])
    assert [lk["url"].split("?")[0] for lk in bus["links"]] == ["/go/kobus", "/go/kobus"]
    assert all(lk["opens"] == "LIST" and lk["prefilled"] for lk in bus["links"])
    assert r["booking"] == {"due_date": "2026-11-17", "days_left": -2, "text": "예매 권장 기한 11/17(화) (면접 7일 전)"}
    assert {e["source"] for e in r["evidence"]} >= {"카카오 로컬", "ODsay 경로", "ODsay 시간표", "ODsay 시내 경로"}
    assert r["basis"]["arrival_buffer_min"] == 45


def test_s1_template_text(s1_state):
    upd, _, _ = run(s1_state)
    text = upd["answer"]
    assert "추천: TRAIN 동대구→수서 · KTX 392 10:20발" in text
    assert "집 출발 09:56 → 면접장 도착 12:40 (도착 기준 13:15, 여유 35분)" in text
    assert "귀가 KTX 341 15:51발 → 집 도착 18:05" in text and "왕복 81,100원" in text
    assert "korail.com/ticket/search/list" in text and "etk.srail.kr" not in text and "잔여석" in text
    assert "기한이 지났으니 바로 예매하세요" in text                          # 11/19 기준 기한(11/17) 지남
    assert upd["response"]["answer_source"] == "template"
    assert upd["last_recommendation"]["outbound"] == "KTX 392 10:20발"


def test_llm_text_used_when_numbers_match(s1_state):
    reply = "KTX 392 10:20발을 타면 12:40에 도착합니다. 귀가는 15:51발, 왕복 81,100원으로 예산 안입니다."
    upd, log, events = run(s1_state, reply)
    assert upd["answer"] == reply and upd["response"]["answer_source"] == "llm"
    assert "사실:" in log[0][1][1] and "10:20" in log[0][1][1]
    assert decisions(events) == []


@pytest.mark.parametrize("reply", ["09:30발 KTX 를 타세요. 왕복 81,100원", "왕복 75,000원입니다", ""])
def test_llm_text_replaced_when_numbers_unknown(s1_state, reply):
    upd, _, events = run(s1_state, reply)
    assert upd["response"]["answer_source"] == "template" and "추천:" in upd["answer"]
    assert decisions(events) == ["응답 교체"]


def test_llm_failure_falls_back(s1_state):
    upd, _, events = run(s1_state, ConnectionError("down"))
    assert "추천:" in upd["answer"] and "LLM 호출 실패" in events[-1].payload["reason"]


def test_unknown_numbers():
    facts = '{"t": "2026-11-24T10:20:00+09:00", "cost": 81100, "x": "9:05"}'
    assert unknown_numbers("10:20 출발, 09:05 도착, 왕복 81,100원", facts) == []
    assert unknown_numbers("11:00 출발, 왕복 80,000원", facts) == ["11:00", "80,000원"]


# ---- 상황별 ----

def test_ask_missing_no_llm():
    upd, log, _ = run(st(missing=["interview_time", "origin"]), reply="쓰면 안 됨")
    assert upd["response"]["kind"] == "ask" and log == []                   # 되묻기는 LLM 없이
    assert upd["answer"].startswith("면접 시작 시각을 알려 주세요") and "출발지" in upd["answer"]


def test_ambiguous_place_lists_candidates():
    r = build_response(st(blocking_error={"code": "AMBIGUOUS", "role": "venue_geocode", "details": {"candidates": [
        {"name": "멀티캠퍼스 역삼", "address": "서울 강남구 테헤란로 212"}, {"name": "멀티캠퍼스 선릉", "address": None}]}}), TODAY)
    assert r["kind"] == "ask" and len(r["candidates"]) == 2
    assert render_text(r) == ("면접 장소로 찾은 곳이 여러 곳입니다. 어느 곳인가요?\n"
                              "1. 멀티캠퍼스 역삼 (서울 강남구 테헤란로 212)\n2. 멀티캠퍼스 선릉 (주소 없음)")


@pytest.mark.parametrize("code, tool, expect", [
    ("MISSING_API_KEY", "geocode_place", "카카오 REST API 키(KAKAO_REST_API_KEY)가 설정되지 않았습니다"),
    ("AUTH_FAILED", "get_timetable", "ODsay API 키(ODSAY_API_KEY) 인증에 실패했습니다"),
    ("RATE_LIMITED", "search_city_route", "잠시 후 다시 시도"),
    ("MISSING_API_KEY", "search_interview_mails", "google_login.py"),
])
def test_blocked_messages(code, tool, expect):
    upd, log, _ = run(st(intent="PLAN_ROUTE", blocking_error={"code": code, "tool": tool}), reply="x")
    assert upd["response"]["kind"] == "blocked" and expect in upd["answer"] and log == []   # S4: 설정 안내


def test_node_error_message():
    upd, _, _ = run(st(error={"node": "execute", "code": "NODE_ERROR", "message": "RuntimeError"}), reply="x")
    assert upd["response"]["kind"] == "error" and "execute 단계" in upd["answer"]
    assert "RuntimeError" not in upd["answer"]


def test_small_talk_usage():
    upd, log, _ = run(st(intent="SMALL_TALK", user_input="안녕, 이거 어떻게 써?"))
    assert upd["response"]["kind"] == "small_talk" and "면접 안내 메일을 붙여넣거나" in upd["answer"]


def test_notice_confirmed_and_ignored():
    draft = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00", "address": "테헤란로 212",
             "source_quotes": {"company": "[가나전자]"}, "unverified_quotes": ["address"]}
    r = build_response(st(intent="PARSE_NOTICE", notice={"notice_type": "CONFIRMED", "draft": draft}, interview=draft), TODAY)
    text = render_text(r)
    assert r["kind"] == "notice" and "가나전자 · 11/24 14:00 (종료 미확인) · 테헤란로 212" in text
    assert "근거를 찾지 못한 항목: address" in text and r["source_quotes"] == {"company": "[가나전자]"}
    ad = build_response(st(intent="PARSE_NOTICE", notice={"notice_type": "AD_NEWSLETTER", "draft": {}}), TODAY)
    assert render_text(ad) == "광고·뉴스레터로 보여 넘어갑니다."


def test_mails_list():
    mails = [{"message_id": "m1", "subject": "[가나전자] 면접 안내", "sender": "hr@ganadi.example", "received_at": "x",
              "processed": False, "body_excerpt": "본문"}]
    r = build_response(st(intent="FETCH_MAIL", tool_results={"t_mails": {"tool": "search_interview_mails", "role": "mails",
                       "items": [{"index": None, "result": {"ok": True, "data": {"mails": mails}}}]}}), TODAY)
    assert r["mails"][0]["subject"] == "[가나전자] 면접 안내" and "body_excerpt" not in r["mails"][0]
    assert "1. [가나전자] 면접 안내" in render_text(r)
    assert "찾지 못했습니다" in render_text({**r, "mails": []})


def test_unsatisfied_with_relax():
    r = build_response(st(intent="PLAN_ROUTE", interview={"start_at": "2026-11-24T08:00:00+09:00"},
                          excluded=[{"reason": "당일 이동 불가 — 가장 빨라도 10:40 도착"}],
                          relax=["전날 이동을 허용하면 전날 출발 안을 찾아볼 수 있습니다"], replan_count=1,
                          plan_strategy="새로 시도할 방법 없음"), TODAY)
    assert r["kind"] == "unsatisfied" and r["strategy"] == "새로 시도할 방법 없음"
    text = render_text(r)
    assert "찾지 못했습니다" in text and "10:40 도착" in text and "전날 이동을 허용하면" in text


def test_small_slack_note():
    from app.agents.nodes.respond import option_card
    o = {"option_id": "x", "kind": "SAME_DAY", "route": "TRAIN A→B", "mode": "TRAIN", "from_name": None,
         "outbound": {"service": "KTX 1 10:00발", "slack_min": 8, "home_depart_at": None, "venue_arrive_at": None,
                      "deadline": None},
         "outbound_alternatives": [{"service": "KTX 0 09:30발", "home_depart_at": None, "venue_arrive_at": None, "ok": True}],
         "return": {}, "notes": []}
    assert "도착 여유가 8분뿐입니다. 놓치면 늦으니 앞 편(KTX 0 09:30발)도 고려하세요" in option_card(o)["notes"]


def test_evidence_labels_list_schedule():
    from app.agents.nodes.respond import evidence
    ev = evidence(st(tool_results={"t_sch": {"tool": "list_schedule", "role": "schedule",
                                             "items": [{"index": None, "result": {"ok": True, "meta": {}}}]}}))
    assert ev == [{"tool": "list_schedule", "source": "캘린더 일정", "ok": 1, "failed": 0, "basis": []}]


def test_day_events_in_response_but_hidden_from_llm(s1_state):
    from app.agents.nodes.respond import llm_view
    sch = {"t_schedule": {"tool": "list_schedule", "role": "schedule", "items": [{"index": None, "result": {
        "ok": True, "data": {"events": [
            {"title": "팀 미팅", "start_at": "2026-11-24T11:00:00+09:00", "end_at": "2026-11-24T12:00:00+09:00",
             "all_day": False, "created_by_agent": False},
            {"title": "휴가", "start_at": "2026-11-24T00:00:00+09:00", "end_at": "2026-11-25T00:00:00+09:00",
             "all_day": True, "created_by_agent": False},
        ]}}}]}}
    r = build_response({**s1_state, "tool_results": {**s1_state["tool_results"], **sch}}, TODAY)
    assert [e["title"] for e in r["day_events"]] == ["팀 미팅"]
    assert r["recommended"]["schedule"]["outbound_depart_at"].startswith("2026-11-24T09:56")
    lv = llm_view(r)
    assert "day_events" not in lv and "schedule" not in lv["recommended"]


def test_small_talk_includes_session_context():
    rec = {"option_id": "o1", "kind": "SAME_DAY", "route": "TRAIN 동대구→서울", "outbound": "KTX 206 10:39발",
           "return": "KTX 61 17:58발", "round_trip_krw": 84300}
    upd, log, _ = run(
        st(intent="SMALL_TALK", user_input="추천안으로 저장해줘",
           interview={"start_at": "2026-11-25T14:00:00+09:00", "address": "서울 멀티캠퍼스 역삼"},
           last_recommendation=rec),
        reply="방금 추천드린 KTX 206(10:39발) 안은 카드의 '이 안으로 계획 저장' 버튼으로 저장하실 수 있습니다.",
    )
    assert upd["response"]["kind"] == "small_talk" and upd["response"]["answer_source"] == "llm"
    sent = log[0][1][1]
    assert "KTX 206 10:39발" in sent and "서울 멀티캠퍼스 역삼" in sent and "이 안으로 계획 저장" in sent
    assert "추천안으로 저장해줘" in upd["conversation_summary"]
