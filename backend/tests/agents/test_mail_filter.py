"""면접 메일 가려내기 (SPEC §5.2, 사용 후 수정 2026-11-19): 코드 규칙 점수 + 애매한 메일만 LLM 한 번.
개인 메일을 쓰지 않는다 — 모두 지어낸 메일이다."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.agents.mail_filter import KEEP_CATEGORIES, mails_from_results, rate_mail, screen_mails
from app.agents.nodes.judge import judge
from app.agents.nodes.respond import build_response, render_text, respond
from app.events import EventBus, RunEmitter
from app.schemas.extract import MailBatchOutput, MailVerdict
from tests.agents.test_agent_e2e import ScriptedLLM
from tests.agents.test_judge_node import ctx, state_for


def mail(mid, subject, body="", sender="인사팀 <hr@company.example>", unsub=False, processed=False):
    return {"message_id": mid, "thread_id": "t_" + mid, "subject": subject, "sender": sender, "received_at": "2026-11-19T09:00:00+09:00",
            "body_excerpt": body, "list_unsubscribe": unsub, "processed": processed}


GOOD_BODY = "11월 24일 오후 2시 본사 3층에서 면접을 진행합니다. 오시는 길은 아래와 같습니다."

KEEP = [
    mail("k1", "[가나전자] 1차 면접 안내", GOOD_BODY),
    mail("k2", "면접 일정 변경 안내", "면접 일시가 11월 26일 오전 10시로 변경되었습니다. 장소는 본사입니다."),
    mail("k3", "[나다상사] 면접 일정 조율 요청", "가능한 일정을 회신해 주세요."),
    mail("k4", "Interview invitation - Backend Engineer", "Your interview is scheduled for 11/24 at 14:00 on Zoom."),
]
DROP = [
    mail("d1", "(광고) 이번 주 추천 채용공고", "면접 보기 좋은 회사"),
    mail("d2", "[사람인] 맞춤 채용공고 도착", "새 공고를 확인하세요", sender="사람인 <noreply@saramin.co.kr>"),
    mail("d3", "면접 합격 후기 모음", "후기를 읽어 보세요"),
    mail("d4", "[다라기업] 서류 전형 결과 안내", "서류 전형에 합격하셨습니다. 다음 단계는 추후 안내드립니다."),
    mail("d5", "이번 주 면접 준비 팁", "면접 질문 모음. 수신거부는 아래에서.", unsub=True),
]
UNSURE = [
    mail("u1", "면접 관련 문의드립니다", "안녕하세요."),
    mail("u2", "[가나전자] 전형 안내", "면접 관련 사항은 11월 24일 오후 2시 본사에서 알려 드립니다."),
]


@pytest.mark.parametrize("m", KEEP, ids=lambda m: m["message_id"])
def test_rules_keep_real_interview_mails(m):
    r = rate_mail(m)
    assert r["decided"] == "keep", r


@pytest.mark.parametrize("m", DROP, ids=lambda m: m["message_id"])
def test_rules_drop_postings_newsletters_and_results(m):
    r = rate_mail(m)
    assert r["decided"] == "drop" and r["reasons"], r


@pytest.mark.parametrize("m", UNSURE, ids=lambda m: m["message_id"])
def test_rules_leave_vague_mails_to_llm(m):
    assert rate_mail(m)["decided"] == "unsure"


def test_rule_details():
    assert rate_mail(KEEP[0])["score"] == 85 and rate_mail(KEEP[0])["label"] == "면접 안내"
    assert rate_mail(KEEP[1])["label"] == "일정 변경" and rate_mail(KEEP[2])["label"] == "일정 조율"
    assert rate_mail(DROP[0])["reasons"] == ["제목에 (광고) 표기"]
    assert "채용 사이트 발신" in rate_mail(DROP[1])["reasons"]
    assert rate_mail(DROP[3])["reasons"] == ["전형 결과 안내"]
    assert rate_mail({}) == {"score": 0, "reasons": ["면접 안내로 보이는 표현이 없음"], "decided": "drop", "label": "면접 안내"}   # 빈 메일도 안전


def test_strong_subject_is_not_overruled_by_one_weak_signal():
    """제목이 '면접 안내'인데 공고 단어가 섞여도 바로 버리지 않는다(애매함 → LLM 또는 본문 가산으로 유지)."""
    m = mail("x", "[가나전자] 신입 모집 면접 안내", GOOD_BODY)
    assert rate_mail(m)["decided"] == "keep"
    assert rate_mail(mail("y", "신입 모집 면접 안내", ""))["decided"] == "unsure"


def test_body_only_mention_is_capped():
    """제목에 면접 언급이 없으면 본문의 날짜·시각·장소만으로 면접 메일로 확정하지 않는다 (코딩테스트 안내 등)."""
    m = mail("c", "[가나전자] 코딩테스트 안내", "합격하면 면접을 봅니다. 11월 20일 오후 2시 본사 3층 장소에서 코딩테스트를 봅니다.")
    assert rate_mail(m)["score"] <= 25 and rate_mail(m)["decided"] == "unsure"


# ---- LLM 단계 ----

class RecLLM:
    """받은 메시지를 기록하고 정해진 결과를 돌려주는 가짜 LLM."""

    def __init__(self, out):
        self.out, self.calls = out, []

    def with_structured_output(self, schema, method, include_raw, **kw):
        outer = self

        class R:
            def invoke(self, messages):
                outer.calls.append(messages)
                return {"parsed": outer.out, "parsing_error": None}
        return R()


def emitter():
    bus, events = EventBus(), []
    bus.subscribe(events.append)
    return RunEmitter(bus, "s_1"), events


def verdicts(*items):
    return MailBatchOutput(verdicts=[MailVerdict(index=i, category=c, reason=r) for i, c, r in items])


def test_llm_is_asked_only_about_unsure_mails_in_one_call():
    mails = [KEEP[0], UNSURE[0], DROP[1], UNSURE[1]]
    llm = RecLLM(verdicts((0, "interview_confirmed", "면접 일정 문의"), (1, "rejection_or_result", "코딩테스트 안내")))
    em, _ = emitter()
    out = screen_mails(mails, lambda task: llm, em)
    assert len(llm.calls) == 1
    text = llm.calls[0][1][1]                                     # human 메시지
    assert "면접 관련 문의드립니다" in text and "전형 안내" in text                  # 애매한 두 통만
    assert "1차 면접 안내" not in text and "맞춤 채용공고" not in text
    assert [m["message_id"] for m in out["kept"]] == ["k1", "u1"] and [m["message_id"] for m in out["dropped"]] == ["d2", "u2"]
    by = {m["message_id"]: m for m in out["kept"]}
    assert (by["k1"]["source"], by["u1"]["source"], by["u1"]["label"]) == ("rule", "llm", "면접 안내")
    assert out["dropped"][1]["source"] == "llm" and out["dropped"][1]["reason"] == "코딩테스트 안내"
    assert out["counts"] == {"total": 4, "kept": 2, "dropped": 2, "by_rule": 2, "by_llm": 2, "unsure": 0}


def test_llm_labels_follow_its_category():
    llm = RecLLM(verdicts((0, "change_notice", "변경"), (1, "schedule_request", "조율")))
    out = screen_mails(UNSURE, lambda task: llm, emitter()[0])
    assert [m["label"] for m in out["kept"]] == [KEEP_CATEGORIES["change_notice"], KEEP_CATEGORIES["schedule_request"]]


def test_no_llm_call_when_rules_decide_everything():
    llm = RecLLM(verdicts())
    out = screen_mails(KEEP + DROP, lambda task: llm, emitter()[0])
    assert llm.calls == [] and out["counts"]["by_llm"] == 0 and len(out["kept"]) == 4 and len(out["dropped"]) == 5


def test_llm_failure_keeps_vague_mails_marked_unsure():
    em, events = emitter()
    out = screen_mails([KEEP[0], DROP[1], UNSURE[0]], lambda task: ScriptedLLM({}), em)     # 구조화 출력 실패
    assert [(m["message_id"], m["source"]) for m in out["kept"]] == [("k1", "rule"), ("u1", "unsure")]
    assert out["counts"]["unsure"] == 1
    assert any(e.payload.get("decision") == "재시도" or e.payload.get("decision") == "사용자 확인" for e in events)


def test_llm_that_skips_a_mail_does_not_drop_it():
    llm = RecLLM(verdicts((0, "ad_newsletter", "광고")))                                   # 두 번째 메일에 답하지 않음
    out = screen_mails(UNSURE, lambda task: llm, emitter()[0])
    assert [m["message_id"] for m in out["dropped"]] == ["u1"]
    assert [(m["message_id"], m["source"]) for m in out["kept"]] == [("u2", "unsure")]


def test_log_has_ids_scores_and_verdicts_but_no_mail_text():
    em, events = emitter()
    llm = RecLLM(verdicts((0, "interview_confirmed", "면접 문의"), (1, "unrelated", "관계없음")))
    screen_mails(KEEP[:1] + DROP[:2] + UNSURE, lambda task: llm, em)
    ev = next(e for e in events if e.payload.get("decision") == "메일 분류")
    blob = json.dumps(ev.payload, ensure_ascii=False)
    assert ev.payload["counts"]["total"] == 5 and {d["id"] for d in ev.payload["decisions"]} == {"k1", "d1", "d2", "u1", "u2"}
    for text in ("가나전자", "채용공고", "hr@company.example", "saramin", "오시는 길"):
        assert text not in blob


def test_mails_from_results():
    ok = {"t_mails": {"role": "mails", "items": [{"index": None, "result": {"ok": True, "data": {"mails": [KEEP[0]]}}}]}}
    assert mails_from_results(ok) == [KEEP[0]]
    assert mails_from_results({"t_mails": {"role": "mails", "items": [{"index": None, "result": {"ok": False}}]}}) is None
    assert mails_from_results({"t_x": {"role": "venue_geocode", "items": []}}) is None


# ---- judge·respond 연결 ----

def mail_state(mails, **over):
    results = {"t_mails": {"tool": "search_interview_mails", "role": "mails",
                           "items": [{"index": None, "result": {"ok": True, "data": {"mails": mails}}}]}}
    return {**state_for("14:00", intent="FETCH_MAIL"), "tool_results": results, **over}


def rt_with(llm):
    rt = ctx()
    rt.context.extra["llm_factory"] = lambda task: llm
    return rt


def test_judge_filters_mails_for_fetch_mail():
    llm = RecLLM(verdicts((0, "interview_confirmed", "면접 문의"), (1, "unrelated", "관계없음")))
    upd = judge(mail_state(KEEP[:2] + DROP[:2] + UNSURE), rt_with(llm))
    review = upd["mail_review"]
    assert [m["message_id"] for m in review["kept"]] == ["k1", "k2", "u1"]
    assert [m["message_id"] for m in review["dropped"]] == ["d1", "d2", "u2"]
    assert upd["satisfied"] is True and upd["route_options"] == []              # 메일 찾기는 동선 판단·재계획과 무관


def test_judge_skips_filter_when_blocked_or_other_intent():
    llm = RecLLM(verdicts())
    assert "mail_review" not in judge(mail_state(KEEP, blocking_error={"code": "MISSING_API_KEY", "tool": "search_interview_mails"}), rt_with(llm))
    assert "mail_review" not in judge({**mail_state(KEEP), "intent": "FACT_QUERY"}, rt_with(llm))     # 메일 찾기가 아니면 거르지 않음
    assert llm.calls == []
    failed = {"t_mails": {"tool": "search_interview_mails", "role": "mails", "items": [{"index": None, "result": {"ok": False}}]}}
    assert "mail_review" not in judge({**mail_state([]), "tool_results": failed}, rt_with(llm))


def review_state():
    llm = RecLLM(verdicts((0, "interview_confirmed", "면접 문의"), (1, "unrelated", "관계없음")))
    return mail_state(KEEP[:1] + DROP[1:2] + UNSURE, **judge(mail_state(KEEP[:1] + DROP[1:2] + UNSURE), rt_with(llm)))


def test_respond_lists_only_kept_mails_and_counts_the_rest():
    r = build_response(review_state(), date(2026, 11, 19))
    assert r["kind"] == "mails" and [m["message_id"] for m in r["mails"]] == ["k1", "u1"]
    assert [m["message_id"] for m in r["dropped"]] == ["d2", "u2"] and r["screened"]["kept"] == 2
    text = render_text(r)
    assert "2통은 면접과 관계없어 보여 뺐습니다" in text and "1. [가나전자] 1차 면접 안내" in text and "채용공고" not in text


def test_respond_empty_after_filtering_says_so():
    r = build_response(mail_state(DROP, **judge(mail_state(DROP), rt_with(RecLLM(verdicts())))), date(2026, 11, 19))
    assert r["mails"] == [] and len(r["dropped"]) == 5
    assert "찾지 못했습니다 (검색된 메일 중 5통은 면접과 관계없어 보여 뺐습니다)" in render_text(r)


def test_unsure_mail_is_marked_in_text():
    out = screen_mails([UNSURE[0]], lambda task: ScriptedLLM({}), emitter()[0])
    r = {"kind": "mails", "mails": out["kept"], "dropped": out["dropped"]}
    assert "[확실하지 않음]" in render_text(r)


def test_dropped_mail_subjects_are_not_sent_to_the_answer_llm():
    seen = []

    class Chat:
        def invoke(self, messages):
            seen.append(messages[1][1])
            return "면접 메일을 찾았습니다."
    rt = rt_with(Chat())
    rt.context.extra["today"] = date(2026, 11, 19)
    respond(review_state(), rt)
    facts = seen[0]
    assert "1차 면접 안내" in facts and "dropped_count" in facts
    assert "맞춤 채용공고" not in facts and "saramin" not in facts


def test_gmail_to_mail_exposes_unsubscribe_header():
    from app.tools.gmail import to_mail
    from tests.tools.test_gmail import message, part
    msg = message("m1", "t1", "뉴스레터", "2026-11-19T09:00:00+09:00", part("text/plain", "본문"))
    assert to_mail(msg)["list_unsubscribe"] is False
    msg["payload"]["headers"].append({"name": "List-Unsubscribe", "value": "<mailto:unsub@example.com>"})
    assert to_mail(msg)["list_unsubscribe"] is True
