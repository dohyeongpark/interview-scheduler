"""analyze_post 노드 — 면접 변경 안내 매칭 (SPEC §2.6) 및 대화로 계획 저장·캘린더 동기화 (SAVE_PLAN). LLM 을 쓰지 않는다.

analyze 바로 뒤에 실행한다.
A) intent == SAVE_PLAN: 직전 추천 안(last_options) 중 사용자가 고른 안을 이동 계획으로 저장하고 캘린더에 동기화한다.
B) notice_type == CHANGE_NOTICE:
   1) 기존 면접 찾기: ① 메일 thread_id ② 회사명이 같고 아직 지나지 않은 면접 [가정]
      ③ 안내에 회사명이 없으면 대화 맥락의 저장된 면접(id 있음) [가정]
      - 0개 → "새 면접으로 등록할까요?" (missing: change_target_unknown)
      - 2개 이상 → "어느 면접인가요?" (missing: change_target_ambiguous, change_candidates)
   2) 변경 내용: 안내 추출 필드를 찾은 면접에 겹쳐 "이전 값 → 새 값 + 원문 인용" 목록을 만든다
   3) DB 는 고치지 않는다. 사용자가 확인하면 apply_interview_change 가 반영하고 연결 계획에 needs_review 를 단다 (M4 API)
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from langgraph.runtime import Runtime

from app.agents.main_graph import AgentContext, AgentState
from app.agents.nodes.analyze import interview_from_fields
from app.agents.plan_checks import save_warnings
from app.agents.timeutil import iso
from app.config import TZ
from app.repositories import interviews as repo
from app.repositories import plans as plan_repo
from app.schemas.extract import InterviewFields
from app.tools.schedule import (AGENT_AUTHOR, INTERVIEW_CATEGORY, delete_conflicting_events,
                                register_plan_to_calendar)

NODE = "analyze_post"
COMPARED = ("company", "start_at", "end_at", "location_name", "address")
FIELD_NAMES = {"company": "회사", "start_at": "시작", "end_at": "종료", "location_name": "장소", "address": "주소"}
KIND_LABEL = {"SAME_DAY": "당일 이동", "OVERNIGHT": "전날 이동 + 1박", "BUDGET": "저렴한 안"}
DELETE_CONFLICT_RE = re.compile(
    r"(겹치|충돌|기존).{0,20}(지우|지워|삭제|없애|제거|빼고|비우)|(지우|지워|삭제|없애|제거).{0,20}(겹치|충돌|기존)"
)


def pick_option(options: list[dict[str, Any]], text: str) -> dict[str, Any]:
    """사용자 발화에서 저장할 동선 안을 고른다. 명시가 없으면 첫 번째(추천 안)."""
    t = (text or "").strip()
    if re.search(r"저렴|싼|버스|저가", t):
        hit = next((o for o in options if o.get("kind") == "BUDGET"), None)
        if hit:
            return hit
    if re.search(r"전날|1박|숙박", t):
        hit = next((o for o in options if o.get("kind") == "OVERNIGHT"), None)
        if hit:
            return hit
    if re.search(r"두\s*번\s*째|2\s*번", t) and len(options) >= 2:
        return options[1]
    if re.search(r"세\s*번\s*째|3\s*번", t) and len(options) >= 3:
        return options[2]
    if re.search(r"당일", t):
        hit = next((o for o in options if o.get("kind") == "SAME_DAY"), None)
        if hit:
            return hit
    return options[0]


def _save_plan_from_chat(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    options = state.get("last_options") or []
    if not options:
        ctx.emitter.llm_decision(NODE, "계획 저장 불가", "직전 추천 동선 안이 없음")
        return {"saved_plan": {"ok": False, "reason": "NO_OPTIONS"}, "respond_only": True}

    option = pick_option(options, state.get("user_input") or "")
    iv = dict(state.get("interview") or {})
    if not iv.get("start_at"):
        return {"saved_plan": {"ok": False, "reason": "NO_INTERVIEW_TIME"}, "respond_only": True}

    db_path = ctx.extra.get("db_path") or (ctx.settings.db_path if ctx.settings else None)
    iid = iv.get("id")
    iv_row = repo.get_interview(int(iid), db_path) if iid is not None else None
    if iv_row is None:
        meta = state.get("notice_meta") or {}
        iid = repo.upsert_draft(ctx.emitter.session_id, iv, source="MAIL" if meta.get("message_id") else "PASTE",
                                db_path=db_path)
        iv_row = repo.get_interview(iid, db_path)
    else:
        iid = int(iid)

    # 같은 면접·같은 종류·같은 출발 시각의 계획이 이미 있으면 중복 생성하지 않고 캘린더만 재동기화
    dep_at = (option.get("outbound") or {}).get("home_depart_at")
    existing = next((p for p in plan_repo.list_plans(db_path)
                     if p.interview_id == iid and p.kind == option.get("kind")
                     and dep_at and iso(p.outbound_depart_at) == dep_at), None)
    already_saved = existing is not None
    if existing is not None:
        pid = existing.id
    else:
        pid = plan_repo.create_plan_from_option(iid, option, db_path)

    # 사용자가 명시적으로 '겹치는/기존 일정 삭제'를 요청한 경우에만 기존 충돌 일정을 삭제한 뒤 새 일정을 동기화한다
    user_text = state.get("user_input") or ""
    delete_requested = bool(DELETE_CONFLICT_RE.search(user_text))
    deleted_conflicts: list[dict[str, Any]] = []
    delete_error: str | None = None
    if delete_requested:
        ctx.emitter.tool_call(NODE, "delete_conflicting_events", {"plan_id": pid}, task_id="t_del_conflicts")
        td = time.perf_counter()
        del_res = delete_conflicting_events(pid, settings=ctx.settings)
        ms_d = int((time.perf_counter() - td) * 1000)
        d_code = del_res.error.code.value if del_res.error else None
        ctx.emitter.tool_result(NODE, "delete_conflicting_events", ok=del_res.ok, duration_ms=ms_d, cached=False,
                                error_code=d_code, task_id="t_del_conflicts")
        if del_res.ok and del_res.data:
            deleted_conflicts = list(del_res.data.get("deleted") or [])
        elif del_res.error:
            delete_error = del_res.error.message

    # 캘린더 동기화 (실패해도 계획 저장 자체는 유지)
    ctx.emitter.tool_call(NODE, "register_plan_to_calendar", {"plan_id": pid}, task_id="t_save_calendar")
    t0 = time.perf_counter()
    cal_res = register_plan_to_calendar(pid, settings=ctx.settings)
    ms = int((time.perf_counter() - t0) * 1000)
    err_code = cal_res.error.code.value if cal_res.error else None
    ctx.emitter.tool_result(NODE, "register_plan_to_calendar", ok=cal_res.ok, duration_ms=ms, cached=False,
                            error_code=err_code, task_id="t_save_calendar")
    if cal_res.ok and cal_res.data:
        calendar_sync = {
            "synced": True, "backend": cal_res.meta.basis,
            "category": cal_res.data.get("category", INTERVIEW_CATEGORY),
            "author": cal_res.data.get("author", AGENT_AUTHOR),
            "dedicated_calendar": bool(cal_res.data.get("dedicated_calendar")),
            "created": len(cal_res.data.get("created") or []), "updated": len(cal_res.data.get("updated") or []),
            "deleted": len(cal_res.data.get("deleted") or []), "kept": len(cal_res.data.get("kept") or []),
            "event_ids": cal_res.data.get("event_ids") or {}, "warnings": cal_res.data.get("warnings") or [],
        }
    else:
        calendar_sync = {
            "synced": False, "error_code": err_code or "CALENDAR_ERROR",
            "error_message": cal_res.error.message if cal_res.error else "캘린더 동기화에 실패했습니다.",
            "category": INTERVIEW_CATEGORY, "author": AGENT_AUTHOR, "dedicated_calendar": False,
            "event_ids": {}, "warnings": [],
        }

    plan = plan_repo.get_plan(pid, db_path)
    overlaps = [o.view() for o in plan_repo.overlaps_for(plan, db_path)] if plan else []
    warnings = save_warnings(plan, iv_row) + [o["message"] for o in overlaps] if plan and iv_row else []
    title = "시내 이동" if str(option.get("route") or "").startswith("CITY") else KIND_LABEL.get(option.get("kind") or "", option.get("kind"))
    ctx.emitter.llm_decision(NODE, "계획 저장",
                             f"계획 {pid} 저장 ({title}, 충돌 삭제={len(deleted_conflicts)}, 캘린더 동기화={calendar_sync['synced']})",
                             plan_id=pid, option_id=option.get("option_id"), already_saved=already_saved,
                             deleted_conflicts=len(deleted_conflicts))
    return {
        "interview": {**iv, "id": iid},
        "selected_option_id": option.get("option_id"),
        "saved_plan": {
            "ok": True,
            "already_saved": already_saved,
            "plan_id": pid,
            "kind": option.get("kind"),
            "option_title": title,
            "route": option.get("route"),
            "outbound_service": (option.get("outbound") or {}).get("service"),
            "return_service": (option.get("return") or {}).get("service"),
            "home_depart_at": dep_at,
            "venue_arrive_at": (option.get("outbound") or {}).get("venue_arrive_at"),
            "return_arrive_at": (option.get("return") or {}).get("home_arrive_at"),
            "round_trip_cost_krw": plan.round_trip_cost_krw if plan else None,
            "booking_due_date": plan.booking_due_date.isoformat() if plan else None,
            "company": (iv_row or {}).get("company"),
            "start_at": (iv_row or {}).get("start_at"),
            "address": (iv_row or {}).get("address") or (iv_row or {}).get("location_name"),
            "delete_requested": delete_requested,
            "deleted_conflicts": deleted_conflicts,
            "delete_error": delete_error,
            "calendar_sync": calendar_sync,
            "overlaps": overlaps,
            "warnings": warnings,
        },
        "respond_only": True,
    }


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
    if state.get("intent") == "SAVE_PLAN":
        return _save_plan_from_chat(state, runtime)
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
