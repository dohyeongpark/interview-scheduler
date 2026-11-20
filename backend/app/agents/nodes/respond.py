"""respond 노드 (SPEC §5.1, FR-11).

1) 코드가 화면용 구조(response)를 만든다 — 시각·요금·링크·예매 기한·제외 사유·근거 Tool 은 전부 여기서 정해진다
2) 답변 문장
   - 되묻기·blocking 오류·노드 오류: 정해진 문장 (LLM 없음 — 빠르고 틀릴 일이 없음)
   - 동선 안·불충족·안내 분석·메일 목록·사실 질문·잡담: PLAN_MODEL 이 response 의 사실만으로 문장을 쓴다
   - LLM 답에 사실에 없는 시각(HH:MM)·금액(N원)이 있거나 LLM 이 실패하면 코드 문장으로 바꾼다 (llm_decision 기록)
3) 맥락: 추천한 안 요약을 last_recommendation 에 남긴다 (ADJUST 판단용, SPEC §5.5)
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from langgraph.runtime import Runtime

from app.agents.links import build_booking_link, build_citymap_link
from app.agents.main_graph import AgentContext, AgentState
from app.agents.timeutil import to_kst
from app.config import TZ

NODE = "respond"
WEEKDAYS = "월화수목금토일"
BOOKING_DUE_DAYS = 7
SMALL_SLACK_MIN = 15          # 추천 편의 도착 여유가 이보다 작으면 메모 (M3 비고)

QUESTIONS = {
    "interview_time": "면접 시작 시각을 알려 주세요. (예: 11월 24일 오후 2시)",
    "interview_date": "면접 날짜를 알려 주세요. (예: 11월 24일)",
    "interview_location": "면접 장소의 주소나 건물 이름을 알려 주세요.",
    "origin": "출발지(집 주소나 가까운 역)를 알려 주세요. 설정에 집 주소를 저장해 두면 다음부터 묻지 않습니다.",
    "interview_past": "면접 일시가 이미 지났습니다. 날짜를 다시 확인해 주세요. (예: 11월 24일 오후 2시)",
    "notice_uncertain": "이 내용이 면접 안내인가요? 맞다면 면접 일시와 장소를 알려 주세요.",
    "llm_unparsed": "요청을 이해하지 못했습니다. 면접 일시·장소·출발지를 한 문장으로 다시 알려 주세요.",
    "change_target_unknown": "변경 안내에 맞는 기존 면접을 찾지 못했습니다. 새 면접으로 등록할까요?",
    "change_target_ambiguous": "변경 안내에 해당하는 면접이 여러 개입니다. 어느 면접인가요?",
    "change_nothing_new": "변경 안내를 확인했지만 저장된 면접과 달라진 내용이 없습니다.",
}
KEY_HINT = {
    "geocode_place": "카카오 REST API 키(KAKAO_REST_API_KEY)", "search_lodging_area": "카카오 REST API 키(KAKAO_REST_API_KEY)",
    "search_intercity_routes": "ODsay API 키(ODSAY_API_KEY)", "get_timetable": "ODsay API 키(ODSAY_API_KEY)",
    "search_city_route": "ODsay API 키(ODSAY_API_KEY)",
    "search_interview_mails": "Google 계정 연결(python scripts/google_login.py)",
}
SOURCES = {"geocode_place": "카카오 로컬", "search_lodging_area": "카카오 로컬(숙박)",
           "search_intercity_routes": "ODsay 경로", "get_timetable": "ODsay 시간표", "search_city_route": "ODsay 시내 경로",
           "search_interview_mails": "Gmail", "list_schedule": "캘린더 일정"}
NOTICE_TEXT = {
    "RESCHEDULE_REQUEST": "면접 일정 조율을 요청하는 메일입니다. 가능한 일정 회신은 직접 보내 주세요.",
    "RESULT_OR_OTHER": "면접 결과·기타 안내로 보여 동선 계획은 만들지 않았습니다.",
    "AD_NEWSLETTER": "광고·뉴스레터로 보여 넘어갑니다.",
}
USAGE = ("면접 안내 메일을 붙여넣거나 \"11월 24일 오후 2시 강남 면접, 대구 출발, 왕복 예산 12만 원\"처럼 말하면 "
         "도착 기준 시각에 맞는 가는 편·귀가편과 왕복 비용, 예약 링크를 찾아 드립니다.")
CAPABILITIES = {
    "save_plan": "대화로 '추천안으로 저장해줘'라고 말하거나 카드의 '이 안으로 계획 저장' 버튼을 누르면 이동 계획이 저장되고 '면접' 카테고리 캘린더(작성자: 면접 일정 에이전트)에 자동 동기화됩니다.",
    "existing_calendar": "'겹치는 일정 지우고 추천안으로 저장해줘'처럼 명시적으로 요청하거나 계획 화면의 '충돌 일정 삭제 후 동기화' 버튼을 누르면 겹치는 기존 일정을 삭제한 뒤 새 면접 일정을 저장할 수 있습니다.",
}


# ---- 공통 ----

def _dt(v: str | None) -> datetime | None:
    return to_kst(datetime.fromisoformat(v)) if v else None


def _hm(v: str | None) -> str:
    d = _dt(v)
    return f"{d:%H:%M}" if d else "-"


def _day(d: date) -> str:
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def _won(v: int | None) -> str:
    return f"{v:,}원" if v is not None else "요금 미확인"


# ---- response 구조 ----

def booking(state: AgentState, today: date) -> dict[str, Any] | None:
    iv = state.get("interview") or {}
    start = _dt(iv.get("start_at"))
    if not start:
        return None
    due = start.date() - timedelta(days=BOOKING_DUE_DAYS)
    return {"due_date": due.isoformat(), "days_left": (due - today).days,
            "text": f"예매 권장 기한 {_day(due)} (면접 {BOOKING_DUE_DAYS}일 전)"}


def _card_link(leg: str, lk: dict[str, Any]) -> dict[str, Any]:
    """화면·답변용 링크. KOBUS·티머니는 GET 으로 조건을 다 채울 수 없어 서버 중간 페이지(/go/…)를 url 로 쓴다 —
    열면 서버가 UTF-8 POST 폼을 자동 제출해 사용자의 브라우저가 조건이 채워진 배차 목록을 연다. post_form 은 카드에 싣지 않는다."""
    row = {"leg": leg, **lk}
    if row.get("go"):
        row["url"] = row.pop("go")
        row["opens"] = (row.pop("post_form", None) or {}).get("opens", row["opens"])
        row["prefilled"] = True
    return row


def conflict_summary(card: dict[str, Any]) -> dict[str, int]:
    """추천 안의 겹치는 일정 개수. moving = 이동 중(가는 길·귀갓길) 겹침 → 조정 필요, interview = 면접 시간 겹침 → 확인 필요."""
    evs = card.get("overlapping_events") or []
    moving = sum(1 for e in evs if e.get("while_moving"))
    return {"count": len(evs), "moving": moving, "interview": len(evs) - moving}


def conflict_notice(r: dict[str, Any]) -> list[tuple[str, str]]:
    """사용자에게 알릴 일정 충돌 안내 [(문장에 꼭 들어갈 말, 문장)]. 판정은 겹침 목록(코드)이 한다 — LLM 이 아니라."""
    out: list[tuple[str, str]] = []
    cf = r.get("conflicts") or {}
    if cf.get("moving"):
        out.append(("조정", "기존 일정과 이동 시간이 겹쳐 조정이 필요합니다. 일정을 옮기거나 다른 동선을 골라 주세요."))
    if cf.get("interview"):
        out.append(("면접 시간", "면접 시간에 걸친 일정이 있습니다. 그 면접 일정이 아니라면 확인해 주세요."))
    if (r.get("schedule_check") or {}).get("status") == "FAILED":
        out.append(("캘린더", "캘린더를 확인하지 못해 일정 충돌은 확인하지 못했습니다 (설정에서 Google 연결 상태를 확인해 주세요)."))
    return out


def llm_view(r: dict[str, Any]) -> dict[str, Any]:
    """답변 LLM 에 보낼 사실. 뺀 메일 제목, 일정 제목·시각은 보내지 않는다 (개수·구간만) — 제목은 화면 카드가 보여 준다."""
    out = {k: v for k, v in r.items() if k not in ("evidence", "dropped", "day_events")}
    if "dropped" in r:
        out["dropped_count"] = len(r["dropped"])
    if r.get("kind") == "plan":
        def strip(c: dict[str, Any]) -> dict[str, Any]:
            return {**{k: v for k, v in c.items() if k != "schedule"},
                    "overlapping_events": [{"phase": e.get("phase"), "while_moving": e.get("while_moving")}
                                           for e in c.get("overlapping_events") or []]}
        out["recommended"] = strip(r["recommended"])
        out["others"] = [strip(c) for c in r.get("others") or []]
        out["conflict_notice"] = [t for _, t in conflict_notice(r)]
    return out


def option_card(o: dict[str, Any]) -> dict[str, Any]:
    d = o.get("detail") or {}
    out = (d.get("outbound") or {}).get("service") or {}
    ret = ((d.get("return_choice") or {}).get("recommended") or {}).get("service") or {}
    links, notes = [], list(o.get("notes") or [])
    if o.get("mode") == "CITY":   # 같은 도시: 편명이 없으니 길찾기 링크
        pts = (o.get("map") or {}).get("points") or []
        if len(pts) >= 2 and out.get("depart_at"):
            links.append({"leg": "길찾기", **build_citymap_link(pts[0], pts[-1], out["depart_at"])})
    elif o.get("from_name") and o.get("to_name") and out.get("depart_at"):
        lk = build_booking_link(o["mode"], o["from_name"], o["to_name"], out["depart_at"], out.get("service_type"))
        links.append(_card_link("가는 편", lk))
        if ret.get("depart_at"):
            links.append(_card_link("귀가편", build_booking_link(o["mode"], o["to_name"], o["from_name"], ret["depart_at"],
                                                                ret.get("service_type"))))
    ob = o.get("outbound") or {}
    if ob.get("slack_min") is not None and 0 <= ob["slack_min"] < SMALL_SLACK_MIN and o.get("outbound_alternatives"):
        earlier = o["outbound_alternatives"][0]
        notes.append(f"도착 여유가 {ob['slack_min']}분뿐입니다. 놓치면 늦으니 앞 편({earlier['service']})도 고려하세요")
    r = o.get("return") or {}
    return {
        "option_id": o["option_id"], "kind": o["kind"], "variant": o.get("variant"), "route": o["route"],
        "outbound": {"service": ob.get("service"), "home_depart": _hm(ob.get("home_depart_at")),
                     "venue_arrive": _hm(ob.get("venue_arrive_at")), "deadline": _hm(ob.get("deadline")),
                     "slack_min": ob.get("slack_min"), "fare_krw": ob.get("fare_krw")},
        "alternatives": [{"service": a["service"], "home_depart": _hm(a["home_depart_at"]),
                          "venue_arrive": _hm(a["venue_arrive_at"]), "ok": a["ok"]}
                         for a in o.get("outbound_alternatives") or []],
        "return": {"available": r.get("available"), "status": r.get("status"), "service": r.get("service"),
                   "home_arrive": _hm(r.get("home_arrive_at")) if r.get("home_arrive_at") else None,
                   "fare_basis": r.get("fare_basis")},
        "cost": o.get("cost"), "budget": o.get("budget"), "lodging_depart_by": o.get("lodging_depart_by"),
        "overlapping_events": o.get("overlapping_events") or [], "notes": notes, "links": links,
        "timeline_outbound": o.get("timeline_outbound"), "timeline_return": o.get("timeline_return"),
        "map": o.get("map"),
        "schedule": {"outbound_depart_at": ob.get("home_depart_at"), "outbound_arrive_at": ob.get("venue_arrive_at"),
                     "return_depart_at": ret.get("depart_at"), "return_arrive_at": r.get("home_arrive_at")},
    }


def day_events(state: AgentState) -> list[dict[str, Any]]:
    """화면 캘린더 타임라인용 기존 일정 목록 (종일·에이전트 일정 제외). LLM 에는 보내지 않는다."""
    out: list[dict[str, Any]] = []
    for e in (state.get("tool_results") or {}).values():
        if e.get("role") != "schedule":
            continue
        for it in e.get("items") or []:
            res = it.get("result") or {}
            if not res.get("ok"):
                continue
            for ev in (res.get("data") or {}).get("events") or []:
                if ev.get("all_day") or ev.get("created_by_agent"):
                    continue
                if ev.get("start_at") and ev.get("end_at"):
                    out.append({"title": ev.get("title") or "(제목 없음)",
                                "start_at": ev["start_at"], "end_at": ev["end_at"]})
    return sorted(out, key=lambda x: x["start_at"])


def evidence(state: AgentState) -> list[dict[str, Any]]:
    """근거 Tool (출처·성공 건수·조회 기준). NFR-07."""
    out: dict[str, dict[str, Any]] = {}
    for e in (state.get("tool_results") or {}).values():
        tool = e.get("tool")
        row = out.setdefault(tool, {"tool": tool, "source": SOURCES.get(tool, tool), "ok": 0, "failed": 0, "basis": []})
        for it in e.get("items") or []:
            res = it.get("result") or {}
            row["ok" if res.get("ok") else "failed"] += 1
            b = (res.get("meta") or {}).get("basis")
            if b and b not in row["basis"]:
                row["basis"].append(b)
    return list(out.values())


def _question(m: str, state: AgentState) -> str:
    start = _dt((state.get("interview") or {}).get("start_at"))
    if m == "interview_past" and start:
        return (f"면접 일시 {start.year}년 {_day(start.date())} {start:%H:%M}은 이미 지났습니다. "
                "날짜를 다시 확인해 주세요. (예: 11월 24일 오후 2시)")
    return QUESTIONS.get(m, m)


def _session_context(state: AgentState) -> dict[str, Any]:
    """현재 세션에 유지 중인 맥락 요약 (SMALL_TALK 후속 질문에서도 앞 대화를 기억하도록)."""
    ctx: dict[str, Any] = {}
    iv = state.get("interview") or {}
    iv_brief = {k: iv.get(k) for k in ("company", "start_at", "end_at", "location_name", "address") if iv.get(k)}
    if iv_brief:
        ctx["interview"] = iv_brief
    org = state.get("origin") or {}
    if org.get("resolved_name") or org.get("query"):
        ctx["origin"] = org.get("resolved_name") or org.get("query")
    cons = {k: v for k, v in (state.get("constraints") or {}).items() if v is not None}
    if cons:
        ctx["constraints"] = cons
    if state.get("last_recommendation"):
        ctx["last_recommendation"] = state["last_recommendation"]
    if state.get("selected_option_id"):
        ctx["selected_option_id"] = state["selected_option_id"]
    if state.get("conversation_summary"):
        ctx["recent_turns"] = state["conversation_summary"]
    return ctx


def _append_summary(prev: str | None, user_input: str, answer: str) -> str:
    """최근 4턴만 짧게 보관 (SPEC §5.5 conversation_summary)."""
    u = " ".join((user_input or "").split())[:120]
    a = " ".join((answer or "").split())[:160]
    lines = [ln for ln in (prev or "").splitlines() if ln.strip()]
    lines.append(f"사용자: {u} → 응답: {a}")
    return "\n".join(lines[-4:])


def build_response(state: AgentState, today: date) -> dict[str, Any]:
    """상황별 화면 구조. kind: error | ask | blocked | small_talk | notice | mails | plan | unsatisfied | fact."""
    err, blocking = state.get("error"), state.get("blocking_error")
    if err:
        return {"kind": "error", "node": err.get("node"), "code": err.get("code")}
    if state.get("missing"):
        return {"kind": "ask", "missing": state["missing"], "questions": [_question(m, state) for m in state["missing"]],
                "interviews": state.get("change_candidates") or []}
    if state.get("change_proposal"):
        return {"kind": "change", **state["change_proposal"]}
    if state.get("saved_plan"):
        sp = state["saved_plan"]
        return {**sp, "plan_kind": sp.get("kind"), "kind": "saved",
                "existing_calendar_policy": CAPABILITIES["existing_calendar"]}
    if blocking:
        if blocking.get("code") == "AMBIGUOUS":
            cands = (blocking.get("details") or {}).get("candidates") or []
            return {"kind": "ask", "missing": ["ambiguous_place"], "role": blocking.get("role"),
                    "candidates": [{"name": c.get("name"), "address": c.get("address")} for c in cands[:5]]}
        return {"kind": "blocked", "code": blocking.get("code"), "tool": blocking.get("tool"),
                "hint": KEY_HINT.get(blocking.get("tool") or "", "API 설정")}
    intent = state.get("intent")
    if intent == "SMALL_TALK" or intent is None:
        return {"kind": "small_talk", "usage": USAGE, "context": _session_context(state), "capabilities": CAPABILITIES}
    if intent == "PARSE_NOTICE":
        n = state.get("notice") or {}
        draft = n.get("draft") or state.get("interview") or {}
        iv = state.get("interview") or {}
        return {"kind": "notice", "notice_type": n.get("notice_type"), "changed_fields": n.get("changed_fields") or [],
                "draft": {k: draft.get(k) for k in ("company", "start_at", "end_at", "location_name", "address",
                                                   "dress_code", "items_to_bring", "notes")},
                "source_quotes": draft.get("source_quotes") or {}, "unverified_quotes": draft.get("unverified_quotes") or [],
                "resolved_place": iv.get("resolved_name"), "text": NOTICE_TEXT.get(n.get("notice_type") or "")}
    if intent == "FETCH_MAIL":
        review = state.get("mail_review")
        if review is not None:   # 면접과 관계없는 메일은 judge 가 걸렀다 (mail_filter)
            return {"kind": "mails", "mails": review["kept"], "dropped": review["dropped"], "screened": review["counts"]}
        mails = []
        for e in (state.get("tool_results") or {}).values():
            if e.get("role") == "mails":
                for it in e.get("items") or []:
                    data = (it.get("result") or {}).get("data") or {}
                    mails += [{k: m.get(k) for k in ("message_id", "subject", "sender", "received_at", "processed")}
                              for m in data.get("mails") or []]
        return {"kind": "mails", "mails": mails}
    if intent == "FACT_QUERY":
        facts = []
        for e in (state.get("tool_results") or {}).values():
            for it in e.get("items") or []:
                res = it.get("result") or {}
                if res.get("ok"):
                    facts.append({"tool": e.get("tool"), "label": it.get("item_label"),
                                  "data": _trim(res.get("data"))})
        return {"kind": "fact", "facts": facts, "evidence": evidence(state)}

    cards = [option_card(o) for o in state.get("route_options") or []]
    excl = state.get("excluded") or []
    basis = dict(state.get("judge_basis") or {})
    if basis.get("arrival_buffer_min") is not None:
        basis["deadline_rule"] = f"도착 기준 시각 = 면접 시작 − 도착 여유 {basis['arrival_buffer_min']}분"
    if basis.get("same_city"):
        basis["city_rule"] = "출발지와 면접장이 같은 도시라 열차·버스 편명 없이 대중교통 평균 소요 시간으로 계산했습니다 (시간표가 아님)"
    if basis.get("trip_type") == "ONE_WAY":
        basis["trip_rule"] = "편도로 계산했습니다 (가는 편만, 예산도 가는 편과 비교). 귀가편이 필요하면 '왕복으로'라고 말하면 됩니다"
    common = {"basis": basis, "excluded": [e["reason"] for e in excl if e.get("stage") != "candidates"][:8],
              "candidate_excluded": list(dict.fromkeys(e["reason"] for e in excl if e.get("stage") == "candidates"))[:5],
              "evidence": evidence(state), "replan_count": state.get("replan_count", 0),
              "interview": {k: (state.get("interview") or {}).get(k) for k in ("company", "start_at", "end_at", "address",
                                                                             "location_name")}}
    if cards:
        return {"kind": "plan", "recommended": cards[0], "others": cards[1:], "booking": booking(state, today),
                "conflicts": conflict_summary(cards[0]), "schedule_check": basis.get("schedule_check"),
                "day_events": day_events(state), **common}
    return {"kind": "unsatisfied", "relax": state.get("relax") or [], "strategy": state.get("plan_strategy"), **common}


def _trim(data: Any, depth: int = 0) -> Any:
    """사실 질문용 Tool 결과 요약 (목록은 앞 5개, 깊이 3)."""
    if depth > 3:
        return "…"
    if isinstance(data, dict):
        return {k: _trim(v, depth + 1) for k, v in data.items() if k not in ("raw", "body_excerpt")}
    if isinstance(data, list):
        return [_trim(v, depth + 1) for v in data[:5]]
    return data


# ---- 코드 문장 ----

def render_text(r: dict[str, Any]) -> str:
    k = r["kind"]
    if k == "error":
        return f"처리 중 문제가 생겨({r.get('node')} 단계) 답을 만들지 못했습니다. 잠시 후 다시 시도해 주세요."
    if k == "ask":
        if r.get("candidates"):
            what = "면접 장소" if r.get("role") == "venue_geocode" else "장소"
            lines = [f"{what}로 찾은 곳이 여러 곳입니다. 어느 곳인가요?"]
            lines += [f"{i}. {c['name']} ({c.get('address') or '주소 없음'})" for i, c in enumerate(r["candidates"], 1)]
            return "\n".join(lines)
        lines = list(r["questions"])
        lines += [f"{i}. {c.get('company') or '회사 미확인'} · {_dt(c['start_at']):%m/%d %H:%M} · {c.get('address') or ''}"
                  for i, c in enumerate(r.get("interviews") or [], 1) if c.get("start_at")]
        return "\n".join(lines)
    if k == "change":
        def show(field: str, v: Any) -> str:
            return f"{_dt(v):%m/%d %H:%M}" if field in ("start_at", "end_at") and v else (v or "없음")
        lines = [f"{r.get('company') or '면접'} 변경 안내입니다. 아래 내용으로 바꿀까요?"]
        for c in r["changes"]:
            quote = f" (원문: \"{c['quote']}\")" if c.get("quote") else ""
            check = "" if c.get("verified", True) else " — 원문에서 근거를 찾지 못했습니다"
            lines.append(f"- {c['label']}: {show(c['field'], c['old'])} → {show(c['field'], c['new'])}{quote}{check}")
        if r.get("affects_route") and r.get("plans"):
            lines.append("확인하면 연결된 이동 계획을 '재검토 필요'로 표시하고, 바뀐 일시·장소로 동선을 다시 찾아 드립니다.")
        if r.get("booked_plans"):
            lines.append("이미 예매한 승차권은 변경·취소가 필요합니다. 예매 서비스에서 직접 바꿔 주세요.")
        return "\n".join(lines)
    if k == "blocked":
        what = {"MISSING_API_KEY": "가 설정되지 않았습니다", "AUTH_FAILED": " 인증에 실패했습니다",
                "RATE_LIMITED": " 호출 한도를 넘었습니다"}.get(r["code"], " 호출에 실패했습니다")
        tail = " 잠시 후 다시 시도해 주세요." if r["code"] == "RATE_LIMITED" else " 설정을 확인한 뒤 다시 시도해 주세요."
        return f"{r['hint']}{what}.{tail}"
    if k == "small_talk":
        return f"안녕하세요. 면접 이동 플래너입니다. {r['usage']}"
    if k == "saved":
        if not r.get("ok"):
            return "아직 저장할 추천 동선 안이 없습니다. 먼저 면접 일시·장소·출발지를 알려 주시면 동선을 찾아 드릴게요."
        head = "이미 저장된 계획입니다. 캘린더를 최신 상태로 다시 동기화했습니다." if r.get("already_saved") else "선택한 동선을 이동 계획으로 저장했습니다."
        lines = [head, f"- 동선: {r.get('option_title') or ''} · {r.get('route') or ''} · {r.get('outbound_service') or ''}".strip()]
        if r.get("round_trip_cost_krw") is not None:
            lines.append(f"- 비용: {_won(r.get('round_trip_cost_krw'))}")
        dels = r.get("deleted_conflicts") or []
        if dels:
            names = ", ".join(f"{d.get('title')}({_hm(d.get('start_at'))}~{_hm(d.get('end_at'))})" for d in dels)
            lines.append(f"- 겹치던 기존 일정 {len(dels)}건 삭제: {names}")
        elif r.get("delete_error"):
            lines.append(f"- 기존 충돌 일정 삭제 실패: {r['delete_error']}")
        elif r.get("delete_requested"):
            lines.append("- 삭제할 기존 충돌 일정이 없었습니다.")
        cs = r.get("calendar_sync") or {}
        if cs.get("synced"):
            lines.append(
                f"- 캘린더 동기화 완료 ({cs.get('backend') or '캘린더'} · 카테고리: {cs.get('category', '면접')} · "
                f"작성자: {cs.get('author', '면접 일정 에이전트')} / 등록 {cs.get('created', 0)} · 갱신 {cs.get('updated', 0)} · 유지 {cs.get('kept', 0)})"
            )
            if not cs.get("dedicated_calendar") and "Google" in str(cs.get("backend") or ""):
                lines.append("- 참고: 별도 '면접' 캘린더로 분리하려면 설정에서 'Google 다시 연결'을 한 번 진행해 주세요.")
        elif cs.get("error_message"):
            lines.append(f"- 캘린더 동기화 실패: {cs['error_message']}")
        return "\n".join(lines)
    if k == "notice":
        if r.get("text"):
            return r["text"]
        d = r["draft"]
        when = f"{_dt(d['start_at']):%m/%d %H:%M}" if d.get("start_at") else "시각 미확인"
        end = f"~{_hm(d['end_at'])}" if d.get("end_at") else " (종료 미확인)"
        head = "면접 변경 안내입니다" if r.get("notice_type") == "CHANGE_NOTICE" else "면접 안내로 확인했습니다"
        lines = [f"{head}: {d.get('company') or '회사 미확인'} · {when}{end} · {d.get('address') or d.get('location_name') or '장소 미확인'}"]
        if r.get("unverified_quotes"):
            lines.append(f"원문에서 근거를 찾지 못한 항목: {', '.join(r['unverified_quotes'])} — 확인해 주세요")
        lines.append("내용이 맞으면 확정해 주세요. 확정하면 동선을 찾아 드립니다.")
        return "\n".join(lines)
    if k == "mails":
        n_drop = len(r.get("dropped") or [])
        skipped = f" (검색된 메일 중 {n_drop}통은 면접과 관계없어 보여 뺐습니다)" if n_drop else ""
        if not r["mails"]:
            return f"최근 받은 면접 안내 메일을 찾지 못했습니다{skipped}. 안내 내용을 붙여넣어 주셔도 됩니다."
        lines = [f"면접 관련 메일을 찾았습니다{skipped}. 분석할 메일 번호를 알려 주세요."]
        lines += [f"{i}. {m['subject']} — {m.get('sender') or ''}{' (확인함)' if m.get('processed') else ''}"
                  f"{' [확실하지 않음]' if m.get('source') == 'unsure' else ''}"
                  for i, m in enumerate(r["mails"], 1)]
        return "\n".join(lines)
    if k == "fact":
        return "조회 결과입니다.\n" + json.dumps(r["facts"], ensure_ascii=False)[:800]
    if k == "unsatisfied":
        lines = ["조건을 모두 만족하는 동선을 찾지 못했습니다."]
        lines += [f"- {x}" for x in r["excluded"][:4]]
        if r["relax"]:
            lines.append("이렇게 바꾸면 가능합니다:")
            lines += [f"- {x}" for x in r["relax"]]
        return "\n".join(lines)
    # plan
    c = r["recommended"]
    ob, rt = c["outbound"], c["return"]
    lines = [f"추천: {c['route']} · {ob['service']}",
             f"- 집 출발 {ob['home_depart']} → 면접장 도착 {ob['venue_arrive']} (도착 기준 {ob['deadline']}, 여유 {ob['slack_min']}분)"]
    if rt.get("service"):
        lines.append(f"- 귀가 {rt['service']} → 집 도착 {rt['home_arrive']}")
    elif rt.get("status") == "NOT_NEEDED":
        lines.append("- 귀가편: 편도로 계산해 정하지 않았습니다 (필요하면 '왕복으로'라고 말해 주세요)")
    elif rt.get("status") == "END_UNKNOWN":
        lines.append("- 귀가편: 면접 종료 시각을 몰라 정하지 않았습니다 (요금은 대표 요금으로 반영)")
    else:
        lines.append("- 귀가편: 면접 당일 돌아오는 편이 없습니다")
    trip = "편도" if rt.get("status") == "NOT_NEEDED" else "왕복"
    lines.append(f"- {trip} {_won((c['cost'] or {}).get('round_trip_krw'))} · {(c['budget'] or {}).get('message', '')}")
    lines += [f"- {n}" for n in c["notes"]]
    lines += [f"- ⚠ {t}" for _, t in conflict_notice(r)]
    lines += [f"- 겹치는 일정: {e['message']}" for e in c["overlapping_events"]]
    for lk in c["links"]:
        lines.append(f"- {lk['leg']} 예약: {lk['label']} {lk['url']} ({lk['conditions']})")
    if r.get("booking"):
        b = r["booking"]
        left = ("기한이 지났으니 바로 예매하세요" if b["days_left"] < 0 else "오늘까지입니다" if b["days_left"] == 0
                else f"{b['days_left']}일 남음")
        lines.append(f"- {b['text']}, {left}")
    for o in r["others"]:
        lines.append(f"다른 안: {o['kind']} {o['route']} · {o['outbound']['service']} · 왕복 {_won((o['cost'] or {}).get('round_trip_krw'))}")
    lines.append("잔여석·실제 운행은 예약 화면에서 확인해 주세요.")
    return "\n".join(lines)


# ---- LLM 문장 + 사실 검사 ----

SYSTEM = """당신은 면접 이동 플래너입니다. 아래 사실(JSON)만으로 사용자에게 한국어로 답합니다.
- 시각·요금·날짜·링크는 사실에 있는 값만 그대로 씁니다. 계산하거나 새 숫자를 만들지 않습니다.
- 도착 기준 시각은 basis.deadline_rule 대로 설명합니다 (환승 여유와 다릅니다).
- candidate_excluded(처음부터 비교에서 뺀 후보)는 묻지 않으면 말하지 않습니다.
- basis.city_rule 이 있으면 같은 도시 안 이동입니다. 편명·열차 얘기 없이 시내 대중교통 소요 시간 기준이라고 한 줄 덧붙입니다.
- conflict_notice 가 있으면 그 내용을 빠짐없이 한 줄로 알립니다. 일정 제목·시각은 쓰지 않습니다 (카드가 보여 줍니다).
- basis.trip_rule 이 있으면 편도입니다. 귀가편·왕복 비용을 말하지 말고 편도 비용으로 설명한 뒤 trip_rule 안내를 덧붙입니다.
- 동선 안이면 추천 안(가는 편, 귀가편, 왕복 비용과 예산), 판단 기준(도착 기준 시각), 주의 메모, 예약 링크와 예매 기한,
  다른 안·제외 사유를 짧게 정리합니다. 잔여석은 예약 화면에서 확인하라고 덧붙입니다.
- 조건을 만족하는 안이 없으면 어떤 제약 때문인지와 완화 제안을 알려 줍니다.
- 잡담·일반 요청(kind=small_talk)일 때: context 에 현재 면접(interview)이나 직전 추천 안(last_recommendation)이 있으면 그 맥락을 정확히 인지해 이어서 답합니다. 추천 안이 이미 있는데 '추천안이 없다'고 말하거나 일반 사용법(usage)을 길게 되풀이하지 않습니다. 계획 저장이나 기존 캘린더 수정·삭제 요청이면 capabilities 대로 안내합니다. 진행 중인 면접·추천이 없고 인사·사용법 질문일 때만 usage 를 안내합니다.
- 계획 저장 결과(kind=saved)일 때: ok=true 면 저장된 동선(option_title·route·outbound_service·round_trip_cost_krw)과 캘린더 동기화 결과(calendar_sync: 카테고리·작성자·등록/갱신 건수)를 명확히 알려 줍니다. deleted_conflicts 가 있으면 어떤 겹치는 기존 일정을 삭제했는지 함께 알립니다. dedicated_calendar 가 false 인 Google 캘린더 응답이면 설정에서 'Google 다시 연결' 시 별도 '면접' 캘린더로 분리된다는 안내를 한 줄 덧붙입니다.
- 마크다운 목록은 써도 되지만 표는 쓰지 않습니다. 10줄 안팎으로 답합니다."""

TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):[0-5]\d(?!\d)")
WON_RE = re.compile(r"(\d[\d,]*)\s*원")


def unknown_numbers(text: str, facts: str) -> list[str]:
    """LLM 문장 속 시각·금액 중 사실에 없는 것."""
    fact_times = {m.group(0).zfill(5) for m in TIME_RE.finditer(facts)}
    fact_nums = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", facts) if n.replace(",", "").isdigit()}
    bad = [m.group(0) for m in TIME_RE.finditer(text) if m.group(0).zfill(5) not in fact_times]
    for m in WON_RE.finditer(text):
        n = m.group(1).replace(",", "")
        if n.isdigit() and int(n) not in fact_nums:
            bad.append(m.group(0))
    return bad


LLM_KINDS = {"small_talk", "notice", "mails", "plan", "unsatisfied", "fact", "saved"}   # change 는 정해진 문장 (확인 질문)


def respond(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    today: date = ctx.extra.get("today") or datetime.now(TZ).date()
    r = build_response(state, today)
    fallback = render_text(r)
    answer, source = fallback, "template"
    if r["kind"] in LLM_KINDS and not ctx.extra.get("no_llm_respond"):
        llm_for = ctx.extra.get("llm_factory")
        if llm_for is None:
            from app.agents.llm import get_llm as llm_for
        # 뺀 메일의 제목·보낸 사람은 LLM 에 보내지 않고 개수만 알린다
        facts = json.dumps(llm_view(r), ensure_ascii=False, default=str)
        try:
            msg = llm_for("plan").invoke([("system", SYSTEM), ("human", f"사용자: {state.get('user_input')}\n사실: {facts}")])
            text = (getattr(msg, "content", msg) or "").strip() if not isinstance(msg, str) else msg.strip()
            bad = unknown_numbers(text, facts + fallback)
            if not text:
                ctx.emitter.llm_decision(NODE, "응답 교체", "LLM 답이 비어 코드 문장을 씀")
            elif bad:
                ctx.emitter.llm_decision(NODE, "응답 교체", "사실에 없는 숫자가 있어 코드 문장을 씀", values=bad[:5])
            else:
                answer, source = text, "llm"
        except Exception as e:  # noqa: BLE001 — 답변 문장 실패는 코드 문장으로 대신
            ctx.emitter.llm_decision(NODE, "응답 교체", f"LLM 호출 실패 ({type(e).__name__})")

    if r["kind"] == "plan" and source == "llm":   # 일정 충돌 알림은 LLM 이 빠뜨려도 붙인다
        missing = [t for key, t in conflict_notice(r) if key not in answer]
        if missing:
            answer += "\n\n" + "\n".join(f"⚠ {t}" for t in missing)

    upd: dict[str, Any] = {
        "answer": answer,
        "response": {**r, "answer_source": source},
        "conversation_summary": _append_summary(state.get("conversation_summary"), state.get("user_input") or "", answer),
    }
    if r["kind"] == "plan":
        c = r["recommended"]
        upd["last_recommendation"] = {"option_id": c["option_id"], "kind": c["kind"], "route": c["route"],
                                      "outbound": c["outbound"]["service"], "return": c["return"].get("service"),
                                      "round_trip_krw": (c["cost"] or {}).get("round_trip_krw")}
    return upd
