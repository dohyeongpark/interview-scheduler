"""analyze 노드 (SPEC §2.2, §2.3, §5.1, PLAN §1.1).

① CHAT_MODEL: 의도, 대화 속 면접 정보·출발지, 제약 변경 (모든 발화)
② EXTRACT_MODEL: 안내 원문이 있을 때만 분류 + 추출 (필드별 source_quote)
구조화 출력이 스키마에 맞지 않으면 1회 재시도(function_calling) → 그래도 안 되면 사용자 확인 (llm_decision 이벤트)
되묻기 판정은 코드가 한다 (SPEC §2.3). Tool 은 부르지 않는다.

상태에 쓰는 값
- intent, intent_reason, notice_type, missing[], respond_only
- interview (맥락), constraints (맥락), origin (맥락), notice (이번 턴의 안내 추출 결과)
"""
from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any

from langgraph.runtime import Runtime
from app.agents.main_graph import AgentContext, AgentState
from app.agents.structured import LLMUnparsed, structured_call
from app.agents.timeutil import at, iso
from app.config import TZ
from app.schemas.extract import NOTICE_TYPE, ConstraintUpdate, IntentOutput, InterviewFields, NoticeOutput, Quoted

NODE = "analyze"
WEEKDAYS = "월화수목금토일"
ROUTE_INTENTS = {"PLAN_ROUTE", "ADJUST"}
IGNORED_NOTICES = {"RESCHEDULE_REQUEST", "RESULT_OR_OTHER", "AD_NEWSLETTER"}   # 알리기만 하고 Tool 을 부르지 않음
INTERVIEW_KEYS = ("company", "start_at", "end_at", "location_name", "address")


# ---- 프롬프트 ----

def _today_line(today: date) -> str:
    return f"오늘은 {today:%Y-%m-%d}({WEEKDAYS[today.weekday()]}) 이고 시간대는 Asia/Seoul 입니다."


def _context_lines(state: AgentState) -> str:
    iv, cons, org = state.get("interview") or {}, state.get("constraints") or {}, state.get("origin") or {}
    lines = []
    if iv:
        lines.append("현재 면접: " + ", ".join(f"{k}={iv[k]}" for k in INTERVIEW_KEYS if iv.get(k)))
    if org.get("resolved_name") or org.get("query"):
        lines.append(f"출발지: {org.get('resolved_name') or org.get('query')}")
    if cons:
        lines.append("현재 제약: " + ", ".join(f"{k}={v}" for k, v in cons.items() if v is not None))
    rec = state.get("last_recommendation")
    if rec:
        lines.append(f"직전 추천 안: {rec.get('kind')} {rec.get('route')} · {rec.get('outbound')} "
                     f"(왕복 {rec.get('round_trip_krw')}원, 조건 변경 요청이면 ADJUST).")
    if state.get("conversation_summary"):
        lines.append("최근 대화:\n" + state["conversation_summary"])
    return "\n".join(lines) or "아직 확인된 면접·제약이 없습니다."


INTENT_SYSTEM = """당신은 면접 이동 플래너의 요청 분석기입니다. 사용자 발화의 의도를 분류하고,
발화에 직접 적힌 면접 정보·출발지·조건 변경만 추출합니다.
- 발화에 없는 값은 null 로 두고 지어내지 않습니다. source_quote 는 발화에서 그대로 복사합니다.
- 메일·문자 원문을 붙여넣은 경우 intent=PARSE_NOTICE 이고, 원문 속 면접 정보는 여기서 추출하지 않습니다(null).
- 조건 변경은 이번 발화가 바꾸는 항목만 채웁니다.
{today}
{context}"""

NOTICE_SYSTEM = """당신은 면접 안내 메일 분석기입니다. 원문을 분류하고 면접 정보를 추출합니다.
- 원문에 없는 값은 null 로 두고 추정하지 않습니다. 특히 종료 시각을 소요 시간으로 계산하지 않습니다.
- source_quote 는 원문 구절을 그대로 복사합니다 (바꾸어 쓰지 않음).
- 날짜에 연도가 없으면 오늘 이후 가장 가까운 날짜로 봅니다.
{today}"""


# ---- 값 정리 ----

def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _quote_ok(q: Quoted, source: str) -> bool:
    return bool(q.source_quote) and _norm(q.source_quote) in _norm(source)


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


def _parse_date(v: str | None) -> date | None:
    if not v or not DATE_RE.match(v.strip()):
        return None
    try:
        return date.fromisoformat(v.strip())
    except ValueError:
        return None


def _parse_time(day: date | None, v: str | None) -> datetime | None:
    """면접 시각은 00:00~23:59 만 받는다 (시간표의 '25:30' 표기는 여기서 쓰지 않음)."""
    if day is None or not v or not HHMM.match(v.strip()):
        return None
    try:
        return at(day, v.strip())
    except ValueError:
        return None


def interview_from_fields(fields: InterviewFields, source: str, base: dict[str, Any] | None = None) -> tuple[
        dict[str, Any], list[str]]:
    """LLM 추출 필드 → interview dict. base 에 덮어쓴다 (null 은 덮어쓰지 않음).

    돌려주는 두 번째 값: 형식이 틀려 버린 필드 (되묻기 사유가 됨).
    """
    iv: dict[str, Any] = dict(base or {})
    quotes: dict[str, str] = dict(iv.get("source_quotes") or {})
    unverified: list[str] = list(iv.get("unverified_quotes") or [])
    invalid: list[str] = []

    def keep(key: str, q: Quoted, value: Any) -> None:
        iv[key] = value
        if q.source_quote:
            quotes[key] = q.source_quote
        if not _quote_ok(q, source):
            unverified.append(key)   # 원문에서 인용을 찾지 못함 → 확인 화면에서 강조
        elif key in unverified:
            unverified.remove(key)

    for key in ("company", "location_name", "address"):
        q: Quoted = getattr(fields, key)
        if q.value:
            if key != "company" and iv.get(key) != q.value.strip():
                for k in ("lat", "lng", "resolved_name", "resolved_address"):   # 장소가 바뀌면 이전 좌표를 버림
                    iv.pop(k, None)
            keep(key, q, q.value.strip())

    base_day = None
    if iv.get("start_at"):
        base_day = datetime.fromisoformat(iv["start_at"]).astimezone(TZ).date()
    day = _parse_date(fields.date.value)
    if fields.date.value and day is None:
        invalid.append("date")
    day = day or base_day
    for key, q in (("start_at", fields.start_time), ("end_at", fields.end_time)):
        if not q.value:
            continue
        t = _parse_time(day, q.value)
        if t is None:
            invalid.append(key if day else "date")
            continue
        keep(key, q, iso(t))
    if day is not None and fields.date.value and not fields.start_time.value and iv.get("start_at"):
        # 날짜만 바뀜 → 기존 시각을 새 날짜로 옮긴다
        for key in ("start_at", "end_at"):
            if iv.get(key):
                old = datetime.fromisoformat(iv[key]).astimezone(TZ)
                iv[key] = iso(at(day, f"{old:%H:%M}"))
        if fields.date.source_quote:
            quotes["date"] = fields.date.source_quote
    if iv.get("start_at") and iv.get("end_at") and iv["end_at"] <= iv["start_at"]:
        invalid.append("end_at")
        iv.pop("end_at")
    iv["source_quotes"] = quotes
    iv["unverified_quotes"] = sorted(set(unverified))
    return iv, sorted(set(invalid))


def merge_constraints(current: dict[str, Any] | None, upd: ConstraintUpdate) -> tuple[dict[str, Any], list[str]]:
    """바뀐 항목만 덮어쓰고 clear 항목은 None 으로 둔다. 범위를 벗어난 값은 버리고 이름을 돌려준다.

    clear 를 None 으로 남기는 이유: 키를 지우면 judge 가 사용자 설정 값(예: 설정 예산)으로 되돌아가기 때문.
    """
    cons = dict(current or {})
    rejected: list[str] = []
    for key in upd.clear:
        cons[key] = None
    values = upd.model_dump(exclude={"clear"})
    checks = {
        "arrival_buffer_min": lambda v: 30 <= v <= 60,
        "earliest_departure": lambda v: bool(HHMM.match(v)),
        "max_transfers": lambda v: 0 <= v <= 5,
        "budget_krw": lambda v: v >= 0,
    }
    for key, v in values.items():
        if v is None:
            continue
        if key in checks and not checks[key](v):
            rejected.append(key)
            continue
        cons[key] = v
    return cons, rejected


# ---- 되묻기 판정 (SPEC §2.3) ----

def is_past(iv: dict[str, Any] | None, now: datetime) -> bool:
    """면접 시작 시각이 이미 지났는가 (지난 날짜 안내를 붙여 넣었거나 연도를 잘못 읽은 경우) [결정 2026-11-19]."""
    start = (iv or {}).get("start_at")
    return bool(start) and datetime.fromisoformat(start).astimezone(TZ) <= now


def missing_for(intent: str, notice_type: str | None, iv: dict[str, Any] | None, origin: dict[str, Any] | None,
                invalid: list[str], now: datetime | None = None) -> list[str]:
    """되물을 항목. 면접 시각이 지났으면 동선을 찾지 않고 날짜부터 확인한다 (interview_past 만 돌려줌)."""
    miss: list[str] = []
    iv = iv or {}
    if intent == "PARSE_NOTICE":
        if notice_type == "UNCERTAIN":
            return ["notice_uncertain"]
        if notice_type != "CONFIRMED":
            return []   # 변경 안내는 analyze_post 가 기존 면접을 찾는다. 그 밖은 알리기만
    elif intent not in ROUTE_INTENTS:
        return []
    if now is not None and is_past(iv, now):
        return ["interview_past"]
    if not iv.get("start_at"):
        miss.append("interview_date" if "date" in invalid else "interview_time")
    if not (iv.get("address") or iv.get("location_name")):
        miss.append("interview_location")
    if intent in ROUTE_INTENTS and not origin:
        miss.append("origin")
    return miss


# ---- 노드 ----

def analyze(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    extra = ctx.extra
    llm_for = extra.get("llm_factory")
    if llm_for is None:
        from app.agents.llm import get_llm as llm_for
    today: date = extra.get("today") or datetime.now(TZ).date()
    # 지난 일정 판단 기준. extra 에 today 만 주면 그날 0시 (테스트가 실제 날짜에 흔들리지 않게)
    now: datetime = extra.get("now") or (datetime.combine(extra["today"], time.min, tzinfo=TZ) if extra.get("today")
                                         else datetime.now(TZ))
    text = state.get("user_input") or ""

    # ① 의도·제약 (CHAT_MODEL)
    try:
        out: IntentOutput = structured_call(  # type: ignore[assignment]
            llm_for("chat"), IntentOutput,
            [("system", INTENT_SYSTEM.format(today=_today_line(today), context=_context_lines(state))),
             ("human", text)], ctx.emitter, NODE, "의도 분류")
    except LLMUnparsed:
        return {"intent": None, "intent_reason": "의도를 판단하지 못함", "missing": ["llm_unparsed"],
                "respond_only": True}
    ctx.emitter.llm_decision(NODE, "의도", out.reason, intent=out.intent)

    upd: dict[str, Any] = {"intent": out.intent, "intent_reason": out.reason, "notice_type": None,
                           "respond_only": False}
    cons, rejected = merge_constraints(state.get("constraints"), out.constraints)
    upd["constraints"] = cons
    if rejected:
        ctx.emitter.llm_decision(NODE, "거부된 제약", "허용 범위를 벗어난 값을 버림", fields=rejected)

    origin = state.get("origin")
    if out.origin.value:
        origin = {"query": out.origin.value.strip(), "source": "chat", "source_quote": out.origin.source_quote}
    if origin is None:
        origin = (extra.get("home_loader") or _default_home)()
    upd["origin"] = origin

    iv = state.get("interview")
    invalid: list[str] = []
    if out.intent != "PARSE_NOTICE" and any(getattr(out.interview, f).value for f in InterviewFields.model_fields):
        iv, invalid = interview_from_fields(out.interview, text, iv)
        iv.setdefault("source", "CHAT")
    notice_type = None

    # ② 안내 원문 분류·추출 (EXTRACT_MODEL)
    notice_text = state.get("notice_text") or (text if out.intent == "PARSE_NOTICE" else None)
    if notice_text:
        upd["intent"] = "PARSE_NOTICE"
        try:
            n: NoticeOutput = structured_call(  # type: ignore[assignment]
                llm_for("extract"), NoticeOutput,
                [("system", NOTICE_SYSTEM.format(today=_today_line(today))), ("human", notice_text)], ctx.emitter, NODE, "안내 분석")
        except LLMUnparsed:
            upd.update(interview=iv, missing=["llm_unparsed"], respond_only=True)
            return upd
        notice_type = NOTICE_TYPE[n.category]
        ctx.emitter.llm_decision(NODE, "안내 분류", n.reason, category=n.category, notice_type=notice_type)
        draft, invalid = interview_from_fields(n.interview, notice_text)
        draft.update(source="PASTE", status="DRAFT",
                     dress_code=n.dress_code.value, items_to_bring=list(n.items_to_bring), notes=n.notes.value)
        upd["notice"] = {"notice_type": notice_type, "category": n.category, "draft": draft,
                         "changed_fields": list(n.changed_fields),
                         "fields": n.interview.model_dump()}   # 변경 안내: 기존 면접 날짜 기준으로 다시 풀기 (analyze_post)
        if notice_type == "CONFIRMED":
            iv = draft          # 새 면접 → 맥락의 면접을 바꾼다 (사용자 확인 전까지 DRAFT)
        upd["respond_only"] = notice_type in IGNORED_NOTICES

    upd["notice_type"] = notice_type
    upd["interview"] = iv
    upd["missing"] = missing_for(upd["intent"], notice_type, iv, origin, invalid, now)
    return upd


def _default_home() -> dict[str, Any] | None:
    from app.repositories.settings import home_origin
    return home_origin()
