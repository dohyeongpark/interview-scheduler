"""메인 Agent 그래프 (SPEC §5.1, §5.4, §5.5).

START → analyze → analyze_post ──(SMALL_TALK / 되묻기 / 알림만·변경 확인 / 오류)──────────────────────▶ respond → END
           │
           ▼
  ┌───▶ plan ──(새 작업 없음 / 되묻기)──▶ respond
  │        │
  │        ▼
  │     execute ──(오류)──▶ respond
  │        │
  │        ▼
  │      judge ──(충족 / 상한 도달 / 재계획 불가)──▶ respond → END
  │        │
  └────────┘ (불충족, 재계획 ≤ MAX_REPLAN 회)

- 노드 함수는 Nodes 로 주입한다 (이 모듈은 노드 구현을 모름). 각 노드는 (state, runtime) → 상태 갱신 dict
- 노드 공통 래퍼: node_start / node_end 이벤트, 예외 → error 이벤트 + state.error → respond 로
- 재계획 상한은 judge 의 replan_count 와 조건부 엣지 두 곳에서 코드로 막는다 (LLM 이 정하지 않음)
- 대화 맥락 (FR-10): thread_id = session_id. MEMORY_KEYS 만 턴을 넘어 남고, 나머지는 턴 시작에 초기화
- Tool 원본 응답은 상태에 남기지 않는다 (tool_results 는 턴 안에서만, 원본은 캐시 테이블)
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.events import EventBus, RunEmitter

MAX_REPLAN = 3

Intent = Literal["PARSE_NOTICE", "FETCH_MAIL", "PLAN_ROUTE", "ADJUST", "FACT_QUERY", "SAVE_PLAN", "SMALL_TALK"]


class AgentState(TypedDict, total=False):
    # ---- 이번 턴 입력 ----
    user_input: str
    notice_text: str | None              # 붙여넣은 안내 원문 (메일 본문 등)
    notice_meta: dict[str, Any] | None   # 메일에서 온 안내면 {message_id, thread_id} (변경 안내 매칭)

    # ---- 대화 맥락 (턴을 넘어 유지, SPEC §5.5) ----
    interview: dict[str, Any] | None     # 확인된 면접 (일시·장소·회사, 필드별 source_quote)
    constraints: dict[str, Any]          # 현재 제약 (도착 여유, 가장 이른 출발, 예산, 전날 이동 허용 ...)
    origin: dict[str, Any] | None        # 출발지(= 귀가지)
    selected_option_id: str | None
    last_recommendation: dict[str, Any] | None   # 직전 추천 요약
    last_options: list[dict[str, Any]]           # 직전 추천 동선 안 목록 (대화 저장 SAVE_PLAN 용)
    conversation_summary: str | None

    # ---- analyze ----
    intent: Intent | None
    intent_reason: str | None
    notice_type: str | None              # CONFIRMED / CHANGE_NOTICE / ...
    missing: list[str]                   # 되묻기 사유 (비어 있으면 진행)
    respond_only: bool                   # Tool 없이 답만 (일정 조율 요청·결과·광고 안내, LLM 출력 실패, SAVE_PLAN)
    notice: dict[str, Any] | None        # 이번 턴 안내 원문 분류·추출 결과 {notice_type, category, draft, changed_fields}
    change_proposal: dict[str, Any] | None   # 변경 안내: 찾은 면접 + 이전 값 → 새 값 (확인 전, DB 미반영)
    change_candidates: list[dict[str, Any]]  # 변경 대상 후보가 여러 개일 때
    saved_plan: dict[str, Any] | None        # SAVE_PLAN 결과 {ok, plan, calendar_sync, ...}

    # ---- plan ----
    task_list: list[dict[str, Any]]      # 이번 턴 전체 작업 {task_id, tool, role, args, fixed_args, for_each, depends_on}
    new_task_ids: list[str]              # 이번 plan 라운드에서 새로 만든 작업 (재계획이면 앞 라운드 작업 제외)
    plan_reason: str | None
    plan_strategy: str | None            # 재계획 때 고른 방법
    rejected_tasks: list[dict[str, Any]]

    # ---- execute ----
    tool_results: dict[str, Any]         # task_id → {tool, args, result(ToolResult dict)}
    blocking_error: dict[str, Any] | None   # asks_user 계열 실패 (MISSING_API_KEY 등) → 재계획하지 않음

    # ---- judge ----
    route_options: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    satisfied: bool | None
    relax: list[str]
    judge_basis: dict[str, Any] | None   # 판단에 쓴 기준 (도착 여유, 예산, 희망 출발, 비교한 경로 수)
    mail_review: dict[str, Any] | None   # 메일 찾기: 면접 메일 {kept[], dropped[], counts} (mail_filter)
    replan_count: int
    replan_requested: bool
    replan_trigger: list[str]

    # ---- respond ----
    answer: str | None
    response: dict[str, Any] | None      # 화면용 구조 (추천 안, 근거, 링크 ...)

    # ---- 공통 ----
    error: dict[str, Any] | None         # 노드 예외 {node, code, message}


MEMORY_KEYS = ("interview", "constraints", "origin", "selected_option_id", "last_recommendation",
               "last_options", "conversation_summary")


def turn_reset(user_input: str, notice_text: str | None = None, notice_meta: dict[str, Any] | None = None
               ) -> AgentState:
    """턴 시작 입력: 맥락(MEMORY_KEYS)은 체크포인트 값을 두고, 턴 단위 값은 비운다."""
    return AgentState(
        user_input=user_input, notice_text=notice_text, notice_meta=notice_meta,
        intent=None, intent_reason=None, notice_type=None, missing=[], respond_only=False, notice=None,
        change_proposal=None, change_candidates=[], saved_plan=None,
        task_list=[], new_task_ids=[], plan_reason=None, plan_strategy=None, rejected_tasks=[],
        tool_results={}, blocking_error=None,
        route_options=[], excluded=[], satisfied=None, relax=[], judge_basis=None, mail_review=None,
        replan_count=0, replan_requested=False, replan_trigger=[],
        answer=None, response=None, error=None,
    )


# ---- 실행 컨텍스트 (체크포인트에 저장되지 않음) ----

@dataclass
class AgentContext:
    emitter: RunEmitter
    registry: Any = None        # app.tools.registry.ToolRegistry
    settings: Any = None        # app.config.Settings
    extra: dict[str, Any] = field(default_factory=dict)


NodeFn = Callable[[AgentState, Runtime[AgentContext]], dict[str, Any]]


def _passthrough(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    return {}


@dataclass
class Nodes:
    analyze: NodeFn
    plan: NodeFn
    execute: NodeFn
    judge: NodeFn
    respond: NodeFn
    analyze_post: NodeFn = _passthrough   # 변경 안내 매칭 (SPEC §2.6). 없으면 그대로 통과


# node_end payload (SPEC §6.1 표). 상태 갱신에서 필요한 키만 뽑는다
def _end_payload(node: str, update: dict[str, Any]) -> dict[str, Any]:
    if node == "analyze":
        return {"intent": update.get("intent"), "notice_type": update.get("notice_type"),
                "reason": update.get("intent_reason"), "missing": update.get("missing", [])}
    if node == "analyze_post":
        cp = update.get("change_proposal") or {}
        return {"interview_id": cp.get("interview_id"), "matched_by": cp.get("matched_by"),
                "fields": [c["field"] for c in cp.get("changes") or []], "missing": update.get("missing")}
    if node == "plan":
        return {"task_list": update.get("task_list", []), "plan_reason": update.get("plan_reason")}
    if node == "execute":
        results = update.get("tool_results") or {}
        return {"tasks": len(results), "failed": sorted(k for k, v in results.items()
                                                        if not (v.get("result") or {}).get("ok", False)),
                "blocking_error": (update.get("blocking_error") or {}).get("code")}
    if node == "judge":
        return {"satisfied": update.get("satisfied"), "options": len(update.get("route_options") or []),
                "excluded": len(update.get("excluded") or []), "replan_count": update.get("replan_count"),
                "replan_requested": update.get("replan_requested", False)}
    if node == "respond":
        return {"answer_chars": len(update.get("answer") or "")}
    return {}


def _wrap(name: str, fn: NodeFn) -> NodeFn:
    def run(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
        em = runtime.context.emitter
        em.node_start(name)
        t0 = time.perf_counter()
        try:
            update = fn(state, runtime) or {}
        except Exception as e:  # noqa: BLE001 — 노드 실패도 respond 에서 안내하고 끝낸다
            code = getattr(e, "code", None)
            code = getattr(code, "value", code) or "NODE_ERROR"
            em.error(name, str(code), f"{name} 단계에서 오류가 발생했습니다 ({type(e).__name__})")
            update = {"error": {"node": name, "code": str(code), "message": type(e).__name__}}
            if name == "respond":   # respond 자체가 실패해도 답은 남긴다
                update["answer"] = FALLBACK_ANSWER
        em.node_end(name, duration_ms=int((time.perf_counter() - t0) * 1000), **_end_payload(name, update))
        return update
    run.__name__ = f"{name}_node"
    return run


FALLBACK_ANSWER = "처리 중 문제가 생겨 답변을 만들지 못했습니다. 잠시 후 다시 시도해 주세요."


# ---- 조건부 엣지 ----

def route_after_analyze(state: AgentState) -> Literal["plan", "respond"]:
    if (state.get("error") or state.get("intent") in (None, "SMALL_TALK") or state.get("missing")
            or state.get("respond_only")):
        return "respond"
    return "plan"


def route_after_plan(state: AgentState) -> Literal["execute", "respond"]:
    """새 작업이 없으면 멈춘다. 재계획에서 새로 할 방법이 없을 때도 같은 결과를 되풀이하지 않고 respond 로."""
    if state.get("error") or state.get("missing") or not state.get("new_task_ids"):
        return "respond"
    return "execute"


def route_after_execute(state: AgentState) -> Literal["judge", "respond"]:
    return "respond" if state.get("error") else "judge"


def route_after_judge(state: AgentState) -> Literal["plan", "respond"]:
    """재계획은 judge 가 요청하고, 상한은 여기서 한 번 더 강제한다."""
    if state.get("error") or state.get("blocking_error") or state.get("satisfied"):
        return "respond"
    if state.get("replan_requested") and state.get("replan_count", 0) <= MAX_REPLAN:
        return "plan"
    return "respond"


def build_graph(nodes: Nodes, checkpointer: Any = None):
    g = StateGraph(AgentState, context_schema=AgentContext)
    for name in ("analyze", "analyze_post", "plan", "execute", "judge", "respond"):
        g.add_node(name, _wrap(name, getattr(nodes, name)))
    g.add_edge(START, "analyze")
    g.add_edge("analyze", "analyze_post")
    g.add_conditional_edges("analyze_post", route_after_analyze, ["plan", "respond"])
    g.add_conditional_edges("plan", route_after_plan, ["execute", "respond"])
    g.add_conditional_edges("execute", route_after_execute, ["judge", "respond"])
    g.add_conditional_edges("judge", route_after_judge, ["plan", "respond"])
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


def request_replan(state: AgentState, satisfied: bool, trigger: list[str]) -> dict[str, Any]:
    """judge 노드가 쓰는 재계획 판단: 불충족 + 상한 미만 + 막힌 오류 없음 → replan_count+1.

    replan 이벤트는 plan 노드가 방법(strategy)을 정한 뒤 발행한다 (SPEC §6.1 payload: count, trigger, strategy).
    """
    count = state.get("replan_count", 0)
    if satisfied or state.get("blocking_error") or count >= MAX_REPLAN:
        return {"replan_requested": False, "replan_count": count, "replan_trigger": trigger}
    return {"replan_requested": True, "replan_count": count + 1, "replan_trigger": trigger}


# ---- 한 턴 실행 ----

@dataclass
class TurnResult:
    session_id: str
    run_id: str
    answer: str
    state: dict[str, Any]


def run_turn(graph, session_id: str, user_input: str, notice_text: str | None = None, *,
             notice_meta: dict[str, Any] | None = None, bus: EventBus | None = None, registry: Any = None,
             settings: Any = None, extra: dict[str, Any] | None = None) -> TurnResult:
    emitter = RunEmitter(bus, session_id)
    ctx = AgentContext(emitter=emitter, registry=registry, settings=settings, extra=extra or {})
    config = {"configurable": {"thread_id": session_id}, "recursion_limit": 40}
    state = graph.invoke(turn_reset(user_input, notice_text, notice_meta), config, context=ctx)
    return TurnResult(session_id=session_id, run_id=emitter.run_id, answer=state.get("answer") or FALLBACK_ANSWER,
                      state=state)
