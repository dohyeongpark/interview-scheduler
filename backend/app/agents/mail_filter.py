"""면접 메일 가려내기 (SPEC §5.2, 사용 후 수정 2026-11-19). Gmail 검색어에 단어만 맞는 메일(채용 공고·뉴스레터·결과 안내 …)을 걸러 낸다.

1단계 코드 규칙 점수 — 빠르고 설명할 수 있다
    + 제목에 면접 안내 표현(면접 안내·일정·일시, 화상 면접 …)  + 본문의 날짜·시각·장소  (제목에 면접 언급이 없으면 본문 가산은 상한)
    − (광고) 표기(바로 제외), 채용 사이트 발신, 공고·후기·뉴스레터성 제목, 수신거부 문구·List-Unsubscribe 헤더, 결과 안내
    점수 ≥ KEEP_SCORE 면접 메일 / ≤ DROP_SCORE 관계없음 / 사이는 애매함
2단계 LLM 한 번 — 애매한 메일만 묶어서 분류 (제목·보낸 사람·본문 앞 300자만 보냄). 실패하면 애매한 메일은 '확실하지 않음'으로 남긴다
실행 로그에는 메일 제목·본문을 남기지 않고 메시지 id·점수·판정만 남긴다(개인 정보).
"""
from __future__ import annotations

import re
from typing import Any

from app.agents.structured import LLMUnparsed, structured_call
from app.schemas.extract import MailBatchOutput

KEEP_SCORE = 45
DROP_SCORE = 10
LLM_EXCERPT_CHARS = 300
KEEP_CATEGORIES = {"interview_confirmed": "면접 안내", "change_notice": "일정 변경", "schedule_request": "일정 조율"}

STRONG_SUBJECT = re.compile(
    r"(면접|인터뷰)\s*(안내|일정|일시|장소|초대|참석|확정|변경|조율|공지|시간)|(면접|인터뷰)\s*전형"
    r"|interview\s*(invitation|invite|schedule|confirmation|details|reminder)"
    r"|(화상|대면|온라인|비대면|임원|실무|최종|[1-3]\s*차)\s*면접", re.I)
SUBJECT_MENTION = re.compile(r"면접|인터뷰|interview", re.I)
BODY_MENTION = SUBJECT_MENTION
AD_MARK = re.compile(r"^\s*[\(\[]\s*광고\s*[\)\]]")
POSTING_SUBJECT = re.compile(
    r"채용\s*(공고|소식|정보|설명회|박람회)|추천\s*(공고|채용|포지션)|공고|모집|인재\s*추천|면접\s*(후기|팁|질문|꿀팁|준비|족보|예상|연습)"
    r"|합격\s*(후기|자소서|스펙)|이력서\s*(열람|등록|관리)|스크랩|지원\s*(현황|완료|접수)|뉴스레터|newsletter|webinar|세미나|이벤트|프로모션", re.I)
RESULT_SUBJECT = re.compile(r"(최종\s*)?(합격|불합격|탈락)|(전형|심사)\s*결과|결과\s*(안내|발표|통보|통지)")
CHANGE_SUBJECT = re.compile(r"변경|연기|취소|재공지")
SCHEDULE_REQUEST_SUBJECT = re.compile(r"조율|가능한\s*(일정|시간)|희망\s*(일정|시간)")
BOARD_SENDERS = ("jobkorea", "saramin", "wanted", "jobplanet", "catch.co.kr", "linkareer", "incruit", "career.co.kr", "rocketpunch",
                 "jumpit", "programmers", "indeed", "linkedin", "glassdoor", "campuspick", "jasoseol", "worknet", "work.go.kr")
DATE_RE = re.compile(r"\d{1,2}\s*월\s*\d{1,2}\s*일|\d{4}[./-]\d{1,2}[./-]\d{1,2}|\d{1,2}/\d{1,2}\s*[\(（]")
TIME_RE = re.compile(r"(오전|오후)\s*\d{1,2}\s*시|\d{1,2}\s*:\s*\d{2}|\d{1,2}\s*시\s*(\d{1,2}\s*분)?")
PLACE_RE = re.compile(r"장소|위치|주소|오시는\s*길|찾아오시는|[0-9]층|빌딩|본사|사옥|zoom|meet|teams|화상|접속", re.I)
UNSUB_RE = re.compile(r"수신\s*거부|구독\s*해지|unsubscribe|광고성\s*정보|발신\s*전용", re.I)


def rate_mail(mail: dict[str, Any]) -> dict[str, Any]:
    """→ {score, reasons[], decided: keep|drop|unsure, label}. 순수 함수."""
    subj, sender = mail.get("subject") or "", mail.get("sender") or ""
    body = mail.get("body_excerpt") or ""
    reasons: list[str] = []
    label = "일정 변경" if CHANGE_SUBJECT.search(subj) else "일정 조율" if SCHEDULE_REQUEST_SUBJECT.search(subj) else "면접 안내"
    if AD_MARK.search(subj):
        return {"score": -100, "reasons": ["제목에 (광고) 표기"], "decided": "drop", "label": label}

    score = 0
    strong = bool(STRONG_SUBJECT.search(subj))
    subject_mention = strong or bool(SUBJECT_MENTION.search(subj))
    if strong:
        score += 45
    elif subject_mention:
        score += 15
    elif BODY_MENTION.search(body):
        score += 5
    if subject_mention or BODY_MENTION.search(body):
        has_date, has_time, has_place = bool(DATE_RE.search(body)), bool(TIME_RE.search(body)), bool(PLACE_RE.search(body))
        bonus = 10 * (has_date + has_time + has_place) + (10 if has_date and has_time else 0)
        score += bonus if subject_mention else min(bonus, 20)

    if POSTING_SUBJECT.search(subj):
        score -= 15 if strong else 35
        reasons.append("채용 공고·후기·뉴스레터성 제목")
    domain = (re.search(r"@([\w.-]+)", sender) or [None, ""])[1].lower() + " " + sender.lower()
    if any(b in domain for b in BOARD_SENDERS):
        score -= 10 if strong else 30
        reasons.append("채용 사이트 발신")
    if mail.get("list_unsubscribe"):
        score -= 25
        reasons.append("수신거부 헤더(뉴스레터)")
    if UNSUB_RE.search(body):
        score -= 20
        reasons.append("본문에 수신거부 문구")
    if RESULT_SUBJECT.search(subj) and not strong:
        score -= 20
        reasons.append("전형 결과 안내")

    decided = "keep" if score >= KEEP_SCORE else "drop" if score <= DROP_SCORE else "unsure"
    if decided == "drop" and not reasons:
        reasons.append("면접 안내로 보이는 표현이 없음")
    return {"score": score, "reasons": reasons, "decided": decided, "label": label}


MAIL_SYSTEM = """당신은 받은편지함에서 '지원자 본인의 면접 일정 안내'만 가려내는 분류기입니다.
각 메일의 보낸 사람·제목·본문 앞부분만 보고 메일마다 하나로 분류합니다.
- interview_confirmed: 면접 일시·장소·방식을 알려 주는 안내
- change_notice: 이미 잡힌 면접의 일시·장소가 바뀐다는 안내
- schedule_request: 면접 가능한 일정을 묻는 조율 요청
- rejection_or_result: 합격·불합격·전형 결과, 코딩테스트·과제·서류 안내 등 면접이 아닌 전형 안내
- ad_newsletter: 채용 공고, 추천 공고, 채용 사이트 알림, 면접 팁·후기, 뉴스레터, 광고
- unrelated: 면접과 관계없는 메일 (검색어가 우연히 들어간 경우)
규칙: 메일에 없는 내용을 지어내지 않는다. 본인에게 온 면접 일정이 아니면 interview_confirmed 로 하지 않는다.
reason 은 40자 이내 한 문장. index 는 입력의 번호 그대로, 입력한 모든 메일에 하나씩 답한다."""


def _llm_messages(batch: list[dict[str, Any]]) -> list[tuple[str, str]]:
    lines = []
    for i, m in enumerate(batch):
        excerpt = re.sub(r"\s+", " ", m.get("body_excerpt") or "")[:LLM_EXCERPT_CHARS]
        lines.append(f"[{i}] 보낸 사람: {m.get('sender') or ''}\n제목: {m.get('subject') or ''}\n본문: {excerpt}")
    return [("system", MAIL_SYSTEM), ("human", "\n\n".join(lines))]


def _ask_llm(batch: list[dict[str, Any]], llm: Any, emitter: Any, node: str) -> dict[int, tuple[str, str]] | None:
    try:
        out = structured_call(llm, MailBatchOutput, _llm_messages(batch), emitter, node, "메일 분류")
    except LLMUnparsed:
        return None
    return {v.index: (v.category, v.reason) for v in out.verdicts if 0 <= v.index < len(batch)}  # type: ignore[attr-defined]


def screen_mails(mails: list[dict[str, Any]], llm_for: Any, emitter: Any, node: str = "judge") -> dict[str, Any]:
    """→ {kept[], dropped[], counts{}}. kept 에는 label·source(rule|llm|unsure)·score, dropped 에는 reason·source."""
    rated = [rate_mail(m) for m in mails]
    unsure_idx = [i for i, r in enumerate(rated) if r["decided"] == "unsure"]
    verdicts: dict[int, tuple[str, str]] | None = {}
    if unsure_idx and llm_for is not None:
        verdicts = _ask_llm([mails[i] for i in unsure_idx], llm_for("extract"), emitter, node)
    asked = {i: k for k, i in enumerate(unsure_idx)}

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    for i, (m, r) in enumerate(zip(mails, rated)):
        base = {k: m.get(k) for k in ("message_id", "subject", "sender", "received_at", "processed")}
        source, verdict, reason = "rule", r["decided"], "; ".join(r["reasons"])
        label = r["label"]
        if r["decided"] == "unsure":
            hit = (verdicts or {}).get(asked[i])
            if hit is None:   # LLM 이 답하지 못함 → 틀리게 버리지 않고 '확실하지 않음'으로 남긴다
                source, verdict = "unsure", "keep"
            else:
                category, why = hit
                source, reason = "llm", why
                verdict = "keep" if category in KEEP_CATEGORIES else "drop"
                label = KEEP_CATEGORIES.get(category, label)
        decisions.append({"id": m.get("message_id"), "source": source, "verdict": verdict, "score": r["score"]})
        if verdict == "keep":
            kept.append({**base, "label": label, "source": source, "score": r["score"]})
        else:
            dropped.append({**base, "reason": reason or "면접 안내가 아님", "source": source})
    counts = {"total": len(mails), "kept": len(kept), "dropped": len(dropped),
              "by_rule": sum(d["source"] == "rule" for d in decisions), "by_llm": sum(d["source"] == "llm" for d in decisions),
              "unsure": sum(d["source"] == "unsure" for d in decisions)}
    emitter.llm_decision(node, "메일 분류", f"{counts['total']}통 중 면접 메일 {counts['kept']}통 "
                         f"(규칙 {counts['by_rule']}, LLM {counts['by_llm']}, 불확실 {counts['unsure']})",
                         counts=counts, decisions=decisions)   # 제목·본문은 싣지 않는다
    return {"kept": kept, "dropped": dropped, "counts": counts}


def mails_from_results(results: dict[str, Any]) -> list[dict[str, Any]] | None:
    """tool_results 에서 T6 결과의 메일 목록. 조회하지 않았거나 실패했으면 None (필터할 것이 없음)."""
    found: list[dict[str, Any]] | None = None
    for e in results.values():
        if e.get("role") != "mails":
            continue
        for it in e.get("items") or []:
            res = it.get("result") or {}
            if res.get("ok"):
                found = (found or []) + list((res.get("data") or {}).get("mails") or [])
    return found
