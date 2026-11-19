"""analyze_post 노드 — 면접 변경 안내 매칭 (SPEC §2.6). LLM 을 쓰지 않는다.

analyze 바로 뒤에 실행한다. notice_type 이 CHANGE_NOTICE 일 때만 일한다 (그 밖에는 그대로 통과).
1) 기존 면접 찾기: ① 메일 thread_id ② 회사명이 같고 아직 지나지 않은 면접 [가정]
   ③ 안내에 회사명이 없으면 대화 맥락의 저장된 면접(id 있음) [가정]
   - 0개 → "새 면접으로 등록할까요?" (missing: change_target_unknown)
   - 2개 이상 → "어느 면접인가요?" (missing: change_target_ambiguous, change_candidates)
2) 변경 내용: 안내 추출 필드를 찾은 면접에 겹쳐 "이전 값 → 새 값 + 원문 인용" 목록을 만든다
   (시각만 바뀐 안내는 기존 면접 날짜를 쓴다)
3) DB 는 고치지 않는다. 사용자가 확인하면 apply_interview_change 가 반영하고 연결 계획에 needs_review 를 단다 (M4 API)
   change_proposal 에 연결 계획·예매 상태를 담아 respond 가 재계획 제안·승차권 경고를 보여 준다
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from langgraph.runtime import Runtime

from app.agents.main_graph import AgentContext, AgentState
from app.agents.nodes.analyze import interview_from_fields
from app.config import TZ
from app.repositories import interviews as repo
from app.schemas.extract import InterviewFields

NODE = "analyze_post"
COMPARED = ("company", "start_at", "end_at", "location_name", "address")
FIELD_NAMES = {"company": "회사", "start_at": "시작", "end_at": "종료", "location_name": "장소", "address": "주소"}


def find_targets(state: AgentState, company: str | None, now: datetime, db_path: Any = None
                 ) -> tuple[list[dict[str, Any]], str]:
    meta = state.get("notice_meta") or {}
    if meta.get("thread_id"):
        found = repo.find_by_thread(meta["thread_id"], db_path)
        if found:
            return found, "thread_id"
    if company:
        return repo.find_upcoming_by_company(company, now, db_path), "company"
    iv = state.get("interview") or {}
    if iv.get("id"):
        cur = repo.get_interview(int(iv["id"]), db_path)
        return ([cur] if cur else []), "context"
    return [], "none"


def build_changes(target: dict[str, Any], notice: dict[str, Any], notice_text: str) -> list[dict[str, Any]]:
    fields = InterviewFields.model_validate(notice["fields"])
    base = {k: target.get(k) for k in COMPARED}
    merged, _ = interview_from_fields(fields, notice_text, base)
    quotes = merged.get("source_quotes") or {}
    changes = []
    for k in COMPARED:
        new = merged.get(k)
        if new is not None and new != target.get(k):
            changes.append({"field": k, "label": FIELD_NAMES[k], "old": target.get(k), "new": new,
                            "quote": quotes.get(k), "verified": k not in (merged.get("unverified_quotes") or [])})
    return changes


def analyze_post(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    notice = state.get("notice") or {}
    if state.get("notice_type") != "CHANGE_NOTICE" or not notice.get("fields"):
        return {}
    ctx = runtime.context
    db_path = ctx.extra.get("db_path")
    now = ctx.extra.get("now") or datetime.now(TZ)
    company = (notice.get("draft") or {}).get("company")
    targets, how = find_targets(state, company, now, db_path)

    if not targets:
        ctx.emitter.llm_decision(NODE, "변경 대상 없음", f"기존 면접을 찾지 못함 ({how})")
        return {"missing": ["change_target_unknown"], "change_proposal": None}
    if len(targets) > 1:
        ctx.emitter.llm_decision(NODE, "변경 대상 여러 개", f"{how} 로 {len(targets)}개", ids=[t["id"] for t in targets])
        return {"missing": ["change_target_ambiguous"], "change_proposal": None,
                "change_candidates": [{"id": t["id"], "company": t.get("company"), "start_at": t.get("start_at"),
                                       "address": t.get("address") or t.get("location_name")} for t in targets]}

    target = targets[0]
    changes = build_changes(target, notice, state.get("notice_text") or state.get("user_input") or "")
    plans = repo.plans_for_interview(target["id"], db_path)
    affects_route = any(c["field"] in repo.ROUTE_FIELDS for c in changes)
    booked = [p["id"] for p in plans if "BOOKED" in (p["outbound_status"], p["return_status"])]
    ctx.emitter.llm_decision(NODE, "변경 대상", f"{how} 로 면접 {target['id']} 을 찾음",
                             interview_id=target["id"], fields=[c["field"] for c in changes])
    return {
        "change_proposal": {"interview_id": target["id"], "matched_by": how, "company": target.get("company"),
                            "changes": changes, "affects_route": affects_route,
                            "plans": [p["id"] for p in plans] if affects_route else [],
                            "booked_plans": booked if affects_route else []},
        "respond_only": True,   # 확인 전에는 Tool 을 부르지 않는다. 확인 후 재계획 제안
        "missing": [] if changes else ["change_nothing_new"],
    }
