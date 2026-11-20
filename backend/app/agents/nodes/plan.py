"""plan 노드 (SPEC §5.1, §5.4, FR-06·FR-09).

PLAN_MODEL 이 Tool 명세·상태 참조·직전 judge 결과를 보고 작업 목록(TaskListOutput)을 만든다 → plan_validator 가 검증.
- 첫 계획에서 동선 계산에 꼭 필요한 role 이 빠지면 표준 템플릿으로 바꾼다 (llm_decision "템플릿 대체")
- LLM 출력을 두 번 못 받으면 표준 템플릿으로 대체한다 (llm_decision "템플릿 대체", PLAN M3 리스크 대응)
- 재계획: 권장 순서(SPEC §5.4)를 프롬프트에 넣고, 새로 할 작업이 없으면 멈춘다 (respond 로)
- 재계획 이벤트(replan)는 여기서 발행한다: count, trigger(불충족 사유), strategy(LLM 이 고른 방법)

상태: task_list(이번 턴 전체, 앞 라운드 포함), new_task_ids, plan_reason, rejected_tasks, missing
"""
from __future__ import annotations

import json
from typing import Any

from langgraph.runtime import Runtime

from app.agents.main_graph import AgentContext, AgentState
from app.agents.plan_validator import state_values, validate_tasks
from app.agents.structured import LLMUnparsed, structured_call
from app.schemas.tasks import RETURN_ROLES, ArgPair, Task, TaskListOutput, TaskOut, is_one_way

NODE = "plan"
ROUTE_INTENTS = {"PLAN_ROUTE", "ADJUST"}
ROUTE_ROLES = ("routes", "outbound_timetable", "inbound_timetable", "access", "egress", "back_access", "back_egress")


def route_roles(state: dict[str, Any]) -> tuple[str, ...]:
    """동선 계산에 꼭 필요한 role. 편도면 귀가 작업(RETURN_ROLES)은 뺀다."""
    if is_one_way(state.get("constraints")):
        return tuple(r for r in ROUTE_ROLES if r not in RETURN_ROLES)
    return ROUTE_ROLES


# ---- 표준 템플릿 ----

def _t(task_id: str, tool: str, role: str, purpose: str, for_each: str | None = None, **args: Any) -> TaskOut:
    return TaskOut(task_id=task_id, tool=tool, role=role, purpose=purpose, for_each=for_each, depends_on=[],
                   args=[ArgPair(name=k, value=v if isinstance(v, str) and v.startswith("{{") else json.dumps(v,
                         ensure_ascii=False)) for k, v in args.items()])


def _places(values: dict[str, Any]) -> tuple[list[TaskOut], str, str]:
    """면접장·출발지 좌표: 이미 있으면 상태 참조, 없으면 geocode 작업."""
    tasks: list[TaskOut] = []
    venue, home = "{{interview.coords}}", "{{origin.coords}}"
    if "interview.coords" not in values:
        tasks.append(_t("t_venue", "geocode_place", "venue_geocode", "면접장 좌표", query="{{interview.place}}"))
        venue = "{{t_venue.places.0}}"
    if "origin.coords" not in values:
        tasks.append(_t("t_home", "geocode_place", "origin_geocode", "출발지 좌표", query="{{origin.place}}"))
        home = "{{t_home.places.0}}"
    return tasks, venue, home


ROLE_TEMPLATES = {
    "routes": lambda v, h: _t("t_routes", "search_intercity_routes", "routes", "도시 간 수단 후보", origin=h, destination=v),
    "outbound_timetable": lambda v, h: _t(
        "t_out", "get_timetable", "outbound_timetable", "면접 당일 가는 편", "{{t_routes.candidates}}",
        mode="{{item.mode}}", from_terminal_id="{{item.from_terminal.id}}", to_terminal_id="{{item.to_terminal.id}}",
        date="{{interview.date}}"),
    "inbound_timetable": lambda v, h: _t(
        "t_in", "get_timetable", "inbound_timetable", "면접 당일 귀가편 (터미널 뒤집기)", "{{t_routes.candidates}}",
        mode="{{item.mode}}", from_terminal_id="{{item.to_terminal.id}}", to_terminal_id="{{item.from_terminal.id}}",
        date="{{interview.date}}"),
    "access": lambda v, h: _t("t_access", "search_city_route", "access", "집 → 출발 터미널", "{{t_routes.candidates}}",
                              **{"from": h, "to": "{{item.from_terminal}}"}),
    "egress": lambda v, h: _t("t_egress", "search_city_route", "egress", "도착 터미널 → 면접장", "{{t_routes.candidates}}",
                              **{"from": "{{item.to_terminal}}", "to": v}),
    "back_access": lambda v, h: _t("t_back_access", "search_city_route", "back_access", "면접장 → 귀가 터미널",
                                   "{{t_routes.candidates}}", **{"from": v, "to": "{{item.to_terminal}}"}),
    "back_egress": lambda v, h: _t("t_back_egress", "search_city_route", "back_egress", "귀가 도착 터미널 → 집",
                                   "{{t_routes.candidates}}", **{"from": "{{item.from_terminal}}", "to": h}),
    # 면접 전후 기존 일정 (충돌 알림용, 선택 정보)
    "schedule": lambda v, h: _t("t_schedule", "list_schedule", "schedule", "면접 전후 기존 일정 확인",
                                from_at="{{interview.window_from}}", to_at="{{interview.window_to}}"),
    # 같은 도시 안 이동 (도시 간 후보가 없을 때): 시내 경로만 조회
    "city_out": lambda v, h: _t("t_city_out", "search_city_route", "city_out", "집 → 면접장 시내 경로", **{"from": h, "to": v}),
    "city_back": lambda v, h: _t("t_city_back", "search_city_route", "city_back", "면접장 → 집 시내 경로", **{"from": v, "to": h}),
}


def routes_same_city(state: dict[str, Any]) -> bool:
    """이번 턴 T1(도시 간 후보) 결과가 '같은 도시'인가 — 그러면 도시 간 시간표 대신 시내 경로를 조회한다."""
    for e in (state.get("tool_results") or {}).values():
        if e.get("role") == "routes":
            for it in e.get("items") or []:
                r = it.get("result") or {}
                if r.get("ok") and (r.get("data") or {}).get("same_city"):
                    return True
    return False


def template_plan(state: AgentState, previous: list[Task]) -> TaskListOutput:
    intent = state.get("intent")
    values = state_values(state)
    done_roles = {t.role for t in previous}
    replan = bool(previous) and bool(state.get("replan_requested"))
    if intent == "FETCH_MAIL":
        return TaskListOutput(tasks=[_t("t_mails", "search_interview_mails", "mails", "면접 메일 찾기")],
                              plan_reason="메일함에서 면접 안내 검색", strategy=None)
    if intent == "PARSE_NOTICE":
        tasks = [] if "interview.coords" in values else [
            _t("t_venue", "geocode_place", "venue_geocode", "안내 속 장소 확인", query="{{interview.place}}")]
        return TaskListOutput(tasks=tasks, plan_reason="안내 속 면접 장소를 좌표로 확인", strategy=None)
    if intent not in ROUTE_INTENTS:
        return TaskListOutput(tasks=[], plan_reason="표준 작업이 없는 의도", strategy=None)

    if replan and routes_same_city(state):
        if "city_out" in done_roles:
            return TaskListOutput(tasks=[], plan_reason="같은 도시라 시내 경로를 이미 조회함", strategy="새로 시도할 방법 없음")
        tasks, venue, home = _places(values)
        tasks.append(ROLE_TEMPLATES["city_out"](venue, home))
        if not is_one_way(state.get("constraints")):
            tasks.append(ROLE_TEMPLATES["city_back"](venue, home))
        return TaskListOutput(tasks=tasks, plan_reason="출발지와 면접장이 같은 도시 → 시내 경로 조회", strategy="시내 경로 조회 (같은 도시)")

    if replan:
        allow = (state.get("constraints") or {}).get("allow_overnight")
        if allow is not False and "outbound_prev_timetable" not in done_roles:
            venue = "{{interview.coords}}" if "interview.coords" in values else "{{t_venue.places.0}}"
            return TaskListOutput(tasks=[
                _t("t_out_prev", "get_timetable", "outbound_prev_timetable", "전날 가는 편", "{{t_routes.candidates}}",
                   mode="{{item.mode}}", from_terminal_id="{{item.from_terminal.id}}",
                   to_terminal_id="{{item.to_terminal.id}}", date="{{interview.prev_date}}"),
                _t("t_lodging", "search_lodging_area", "lodging_area", "면접장 근처 숙박 밀집 확인", center=venue,
                   radius_m=1000),
            ], plan_reason="당일 이동 불가 → 전날 이동 안 추가", strategy="전날 이동 안 추가 (SPEC §5.4 ③)")
        return TaskListOutput(tasks=[], plan_reason="같은 수단 다른 편·다른 수단은 이미 모두 비교함, 전날 이동은 "
                              + ("사용자 조건으로 제외" if allow is False else "이미 시도함"),
                              strategy="새로 시도할 방법 없음")

    tasks, venue, home = _places(values)
    tasks += [ROLE_TEMPLATES[r](venue, home) for r in route_roles(state)]
    tasks.append(ROLE_TEMPLATES["schedule"](venue, home))
    return TaskListOutput(tasks=tasks, plan_reason=(
        "면접장·출발지 좌표 → 도시 간 후보 → 가는 편 시간표 → 시내 구간 (편도라 귀가편 제외)" if is_one_way(state.get("constraints"))
        else "면접장·출발지 좌표 → 도시 간 후보 → 가는 편·귀가편 시간표 → 시내 구간"), strategy=None)


# ---- 프롬프트 ----

SYSTEM = """당신은 면접 이동 플래너의 작업 계획기입니다. 아래 Tool 명세만 써서 사용자 요청에 필요한 작업 목록을 만듭니다.

규칙
- tool 은 명세에 있는 이름만, role 은 결과를 쓸 자리입니다. 동선 계산(PLAN_ROUTE·ADJUST)에는
  routes, outbound_timetable, inbound_timetable, access, egress, back_access, back_egress 가 모두 필요합니다.
  제약 trip_type 이 ONE_WAY(편도)이면 귀가 작업(inbound_timetable, back_access, back_egress)은 만들지 않습니다.
- 인자 value 는 JSON 리터럴 또는 참조입니다. 터미널 ID·좌표처럼 앞 결과에서 오는 값은 지어내지 말고 참조를 씁니다.
  · 상태 참조: {state_refs}
  · 앞 작업 결과: {{{{<task_id>.<경로>}}}} 예) {{{{t_home.places.0}}}}, {{{{t_routes.candidates}}}}
  · 후보마다 반복: for_each="{{{{t_routes.candidates}}}}" 이고 인자에 {{{{item.mode}}}}, {{{{item.from_terminal.id}}}},
    {{{{item.to_terminal.id}}}}, {{{{item.from_terminal}}}}(좌표 포함) 을 씁니다. 귀가편은 터미널을 뒤집습니다.
- 면접 날짜·장소·출발지는 사용자 조건입니다. 상태 참조로만 채우고 바꾸지 않습니다.
- 이미 끝난 작업은 다시 만들지 않습니다. 새 작업만 냅니다.
- 첫 계획에서는 당일 이동만 확인합니다. 전날 시간표(outbound_prev_timetable)·숙박(lodging_area)은 재계획에서 추가합니다
  (사용자가 전날 이동을 원한다고 한 경우 allow_overnight=true 이면 첫 계획에 넣어도 됩니다).

표준 작업 목록 예 (첫 계획)
{example}

Tool 명세
{tools}"""

REPLAN = """
재계획 {count}회째입니다. 직전 판단에서 조건을 만족하는 안이 없었습니다.
불충족 사유: {trigger}
완화 제안: {relax}
이미 한 작업: {done}
권장 순서 (SPEC §5.4) — 앞에서부터 새로 할 수 있는 것을 고르고, strategy 에 무엇을 골랐는지 적습니다.
  1. 같은 수단의 다른 편: 이미 받은 시간표를 다시 쓰므로 새 작업이 필요 없습니다.
  2. 다른 도시 간 수단: routes 결과의 다른 후보 중 시간표를 아직 받지 않은 후보만 get_timetable 을 부릅니다.
  3. 전날 이동 안 추가 (allow_overnight 가 false 가 아닐 때): outbound_prev_timetable(date={{{{interview.prev_date}}}})
     과 lodging_area 를 추가합니다.
새로 할 작업이 없으면 tasks 를 비우고 strategy 에 이유를 적습니다."""


def _state_summary(state: AgentState) -> str:
    values = state_values(state)
    cons = state.get("constraints") or {}
    return (f"의도: {state.get('intent')}\n발화: {state.get('user_input')}\n"
            f"상태 참조 값: {json.dumps(values, ensure_ascii=False)}\n"
            f"제약: {json.dumps(cons, ensure_ascii=False)}")


def build_messages(state: AgentState, registry: Any, previous: list[Task]) -> list[tuple[str, str]]:
    example_state = {**state, "replan_requested": False}
    example = json.dumps([t.model_dump() for t in template_plan(example_state, []).tasks], ensure_ascii=False)
    system = SYSTEM.format(state_refs=", ".join("{{" + r + "}}" for r in state_values(state)) or "(아직 없음)",
                           example=example, tools=registry.prompt_text())
    if previous and state.get("replan_requested"):
        system += REPLAN.format(count=state.get("replan_count", 0), trigger="; ".join(state.get("replan_trigger") or []),
                                relax="; ".join(state.get("relax") or []) or "없음",
                                done=", ".join(f"{t.task_id}({t.role})" for t in previous))
    return [("system", system), ("human", _state_summary(state))]


# ---- 노드 ----

def plan(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    em = ctx.emitter
    registry = ctx.registry
    if registry is None:
        from app.tools.registry import default_registry as registry
    llm_for = ctx.extra.get("llm_factory")
    if llm_for is None:
        from app.agents.llm import get_llm as llm_for

    previous = [Task.model_validate(t) for t in state.get("task_list") or []]
    replan = bool(previous) and bool(state.get("replan_requested"))

    source = "llm"
    if replan and routes_same_city(state):   # 같은 도시는 정해진 작업 (LLM 에 맡기지 않음)
        out, source = template_plan(state, previous), "template"
    else:
        try:
            out: TaskListOutput = structured_call(llm_for("plan"), TaskListOutput,  # type: ignore[assignment]
                                                  build_messages(state, registry, previous), em, NODE, "작업 계획")
        except LLMUnparsed:
            out, source = template_plan(state, previous), "template"
            em.llm_decision(NODE, "템플릿 대체", "LLM 작업 계획을 받지 못해 표준 작업 목록을 씀")


    v = validate_tasks(out, state, registry, previous)
    for r in v.rejected:
        em.llm_decision(NODE, "거부된 작업", r.reason, task_id=r.task_id, tool=r.tool)
    for c in v.corrections:
        em.llm_decision(NODE, "인자 교정", c)

    # 첫 계획에서 동선 계산 role 이 빠지면 표준 작업 목록으로 바꾼다 (ID·참조가 섞이지 않게 통째로)
    if not v.missing and not replan and state.get("intent") in ROUTE_INTENTS and source == "llm":
        lacking = [r for r in route_roles(state) if r not in {t.role for t in v.tasks}]
        if lacking:
            out, source = template_plan(state, previous), "template"
            v = validate_tasks(out, state, registry, previous)
            em.llm_decision(NODE, "템플릿 대체", f"동선 계산에 필요한 작업이 빠짐: {', '.join(lacking)}")

    if not replan and state.get("intent") in ROUTE_INTENTS and "schedule" not in {t.role for t in v.tasks}:
        # LLM 이 일정 조회를 빠뜨려도 넣는다. 면접 시각을 아직 모르면 값을 못 채워 조용히 건너뛴다
        extra = validate_tasks(TaskListOutput(tasks=[ROLE_TEMPLATES["schedule"]("", "")], plan_reason="", strategy=None),
                               state, registry, previous + v.tasks, replan=False)
        v.tasks += extra.tasks

    if replan:
        em.replan(NODE, count=state.get("replan_count", 0), trigger=state.get("replan_trigger") or [],
                  strategy=out.strategy or out.plan_reason)
    em.llm_decision(NODE, "계획", out.plan_reason, source=source, new_tasks=[t.task_id for t in v.tasks])

    return {"task_list": [t.view() for t in previous + v.tasks], "new_task_ids": [t.task_id for t in v.tasks],
            "plan_reason": out.plan_reason, "plan_strategy": out.strategy,
            "rejected_tasks": [r.model_dump() for r in v.rejected], "missing": v.missing}

