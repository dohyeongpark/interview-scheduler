"""plan 노드·검증기 (SPEC §5.1 검증 규칙, §5.4 재계획) — 가짜 LLM 으로 검사."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.agents.main_graph import AgentContext, turn_reset
from app.agents.nodes.plan import ROUTE_ROLES, plan, template_plan
from app.agents.plan_validator import state_values, validate_tasks
from app.events import EventBus, EventType, RunEmitter
from app.schemas.tasks import ArgPair, Task, TaskListOutput, TaskOut, literal, parse_ref
from app.tools.registry import default_registry as REG

INTERVIEW = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00", "end_at": "2026-11-24T15:00:00+09:00",
             "address": "서울 강남구 테헤란로 212"}
ORIGIN = {"query": "반월당역", "source": "chat"}
STATE = {"intent": "PLAN_ROUTE", "interview": INTERVIEW, "origin": ORIGIN, "constraints": {"budget_krw": 120000},
         "user_input": "어떻게 가?"}


def task(task_id, tool, role, for_each=None, depends_on=None, **args) -> TaskOut:
    return TaskOut(task_id=task_id, tool=tool, role=role, for_each=for_each, depends_on=depends_on or [],
                   purpose="test", args=[ArgPair(name=k, value=v if isinstance(v, str) and v.startswith("{{")
                                                  else json.dumps(v, ensure_ascii=False)) for k, v in args.items()])


def out(*tasks, reason="test", strategy=None) -> TaskListOutput:
    return TaskListOutput(tasks=list(tasks), plan_reason=reason, strategy=strategy)


def by_id(v):
    return {t.task_id: t for t in v.tasks}


# ---- 참조 ----

def test_parse_ref_and_literal():
    assert parse_ref("{{t_home.places.0}}") == ("t_home", ["places", "0"])
    assert parse_ref(" {{ interview.date }} ") == ("interview", ["date"])
    assert parse_ref("집은 {{origin.place}}") is None            # 값 전체가 참조일 때만
    assert literal('"TRAIN"') == "TRAIN" and literal("1500") == 1500 and literal("반월당역") == "반월당역"
    assert literal("{{item.mode}}") == "{{item.mode}}"


def test_state_values():
    v = state_values({**STATE, "origin": {**ORIGIN, "lat": 35.86, "lng": 128.59}})
    assert v["interview.date"] == "2026-11-24" and v["interview.prev_date"] == "2026-11-23"
    assert v["interview.place"] == "서울 강남구 테헤란로 212" and "interview.coords" not in v
    assert v["origin.place"] == "반월당역" and v["origin.coords"] == {"lat": 35.86, "lng": 128.59}


# ---- 표준 템플릿 ----

def test_template_first_plan_is_valid_and_complete():
    v = validate_tasks(template_plan(STATE, []), STATE, REG)
    assert v.rejected == [] and v.missing == [] and v.corrections == []
    ids = [t.task_id for t in v.tasks]
    assert ids[:3] == ["t_venue", "t_home", "t_routes"]          # 의존 순서
    assert {t.role for t in v.tasks} >= set(ROUTE_ROLES)
    t = by_id(v)
    assert t["t_venue"].args == {"query": "서울 강남구 테헤란로 212"} and t["t_venue"].fixed_args == {"query": "서울 강남구 테헤란로 212"}
    assert t["t_out"].args["date"] == "2026-11-24" and t["t_out"].for_each == "{{t_routes.candidates}}"
    assert t["t_in"].args["from_terminal_id"] == "{{item.to_terminal.id}}"   # 귀가편은 터미널 뒤집기
    assert t["t_routes"].depends_on == ["t_home", "t_venue"]
    assert t["t_access"].args == {"from": "{{t_home.places.0}}", "to": "{{item.from_terminal}}"}


def test_template_uses_known_coords():
    st = {**STATE, "origin": {**ORIGIN, "lat": 35.86, "lng": 128.59}}
    v = validate_tasks(template_plan(st, []), st, REG)
    assert "t_home" not in by_id(v)
    assert by_id(v)["t_routes"].args["origin"] == {"lat": 35.86, "lng": 128.59}


def test_template_replan_adds_overnight_then_nothing():
    first = validate_tasks(template_plan(STATE, []), STATE, REG).tasks
    st = {**STATE, "replan_requested": True, "replan_count": 1}
    r1 = template_plan(st, first)
    v = validate_tasks(r1, st, REG, first)
    assert [t.role for t in v.tasks] == ["outbound_prev_timetable", "lodging_area"]
    assert by_id(v)["t_out_prev"].args["date"] == "2026-11-23"
    assert r1.strategy.startswith("전날 이동 안 추가")
    r2 = template_plan(st, first + v.tasks)
    assert r2.tasks == [] and r2.strategy == "새로 시도할 방법 없음"


def test_template_replan_respects_no_overnight():
    first = validate_tasks(template_plan(STATE, []), STATE, REG).tasks
    st = {**STATE, "constraints": {"allow_overnight": False}, "replan_requested": True, "replan_count": 1}
    r = template_plan(st, first)
    assert r.tasks == [] and "사용자 조건으로 제외" in r.plan_reason


@pytest.mark.parametrize("intent, roles", [("FETCH_MAIL", ["mails"]), ("PARSE_NOTICE", ["venue_geocode"]),
                                           ("FACT_QUERY", [])])
def test_template_other_intents(intent, roles):
    st = {**STATE, "intent": intent}
    assert [t.role for t in validate_tasks(template_plan(st, []), st, REG).tasks] == roles


# ---- 검증 규칙 ----

def test_unknown_tool_and_role_mismatch_rejected():
    v = validate_tasks(out(task("t1", "book_ticket", "fact"),
                           task("t2", "geocode_place", "routes", query="강남"),
                           task("t3", "geocode_place", "fact", query="강남역")), STATE, REG)
    assert [(r.task_id, r.reason) for r in v.rejected] == [
        ("t1", "등록되지 않은 Tool: book_ticket"), ("t2", "role routes 은 search_intercity_routes 로만 할 수 있음")]
    assert [t.task_id for t in v.tasks] == ["t3"]


def test_unresolvable_state_ref_asks_user():
    st = {**STATE, "interview": {"start_at": INTERVIEW["start_at"]}, "origin": None}
    v = validate_tasks(template_plan(st, []), st, REG)
    assert v.missing == ["interview_location", "origin"]          # 실행하지 않고 되묻기


def test_fixed_args_cannot_change():
    v = validate_tasks(out(
        task("t_venue", "geocode_place", "venue_geocode", query="부산역"),               # 장소를 바꾸려 함
        task("t_out", "get_timetable", "outbound_timetable", mode="TRAIN", from_terminal_id=1, to_terminal_id=2,
             date="2026-12-01")), STATE, REG)                                            # 날짜를 바꾸려 함
    t = by_id(v)
    assert t["t_venue"].args["query"] == "서울 강남구 테헤란로 212"
    assert t["t_out"].args["date"] == "2026-11-24" and t["t_out"].fixed_args == {"date": "2026-11-24"}
    assert len(v.corrections) == 2 and "사용자 조건 값으로 고정" in v.corrections[0]


def test_fixed_args_kept_on_replan_even_if_state_ref_given_differently():
    st = {**STATE, "replan_requested": True}
    v = validate_tasks(out(task("t_out_prev", "get_timetable", "outbound_prev_timetable", "{{t_routes.candidates}}",
                                mode="{{item.mode}}", from_terminal_id="{{item.from_terminal.id}}",
                                to_terminal_id="{{item.to_terminal.id}}", date="{{interview.date}}")),
                       st, REG, [Task(task_id="t_routes", tool="search_intercity_routes", role="routes", args={})])
    assert by_id(v)["t_out_prev"].args["date"] == "2026-11-23"     # 전날 이동은 전날 날짜로 고정


def test_unknown_arg_dropped_and_required_missing_rejected():
    v = validate_tasks(out(task("t1", "geocode_place", "fact", query="강남역", radius=3),
                           task("t2", "search_city_route", "fact", to={"lat": 37.5, "lng": 127.0})), STATE, REG)
    assert by_id(v)["t1"].args == {"query": "강남역"} and "모르는 인자 radius" in v.corrections[0]
    assert v.rejected[0].task_id == "t2" and "필수 인자 없음: from" in v.rejected[0].reason


def test_literal_args_validated_now():
    v = validate_tasks(out(task("t1", "search_lodging_area", "fact", center={"lat": 37.5, "lng": 127.0},
                                radius_m=99999)), STATE, REG)
    assert v.rejected[0].reason.startswith("인자 형식 오류")


def test_refs_add_dependencies_and_bad_refs_cascade():
    v = validate_tasks(out(
        task("t_routes", "search_intercity_routes", "routes", origin="{{t_home.places.0}}",
             destination="{{t_venue.places.0}}"),                                       # 없는 작업 참조
        task("t_out", "get_timetable", "outbound_timetable", "{{t_routes.candidates}}", mode="{{item.mode}}",
             from_terminal_id="{{item.from_terminal.id}}", to_terminal_id="{{item.to_terminal.id}}"),
    ), STATE, REG)
    reasons = {r.task_id: r.reason for r in v.rejected}
    assert reasons["t_routes"].startswith("알 수 없는 작업 참조") and reasons["t_out"].startswith("앞 작업이 거부됨")
    assert v.tasks == []


def test_item_ref_needs_for_each_and_for_each_needs_task_ref():
    v = validate_tasks(out(
        task("t1", "get_timetable", "fact", mode="{{item.mode}}", from_terminal_id=1, to_terminal_id=2),
        task("t2", "get_timetable", "fact", "{{interview.date}}", mode="TRAIN", from_terminal_id=1, to_terminal_id=2),
    ), STATE, REG)
    assert [r.reason for r in v.rejected] == ["for_each 없이 {{item...}} 참조를 씀",
                                              "for_each 는 앞 작업 결과 목록 참조여야 함"]


def test_cycle_and_duplicate_rejected():
    v = validate_tasks(out(
        task("a", "search_city_route", "fact", **{"from": "{{b.places.0}}", "to": {"lat": 1, "lng": 1}}),
        task("b", "search_city_route", "fact", **{"from": "{{a.places.0}}", "to": {"lat": 1, "lng": 1}}),
        task("c", "geocode_place", "fact", query="x"), task("c", "geocode_place", "fact", query="y"),
    ), STATE, REG)
    reasons = sorted((r.task_id, r.reason) for r in v.rejected)
    assert reasons == [("a", "순환 의존"), ("b", "순환 의존"), ("c", "작업 ID 중복")]
    assert [t.task_id for t in v.tasks] == ["c"]


def test_overnight_roles_rejected_when_user_forbids():
    st = {**STATE, "constraints": {"allow_overnight": False}}
    v = validate_tasks(out(task("t_l", "search_lodging_area", "lodging_area", center={"lat": 37.5, "lng": 127.0})),
                       st, REG)
    assert v.rejected[0].reason == "전날 이동은 사용자 조건으로 제외"


def test_previous_ids_are_known_and_not_reusable():
    prev = [Task(task_id="t_routes", tool="search_intercity_routes", role="routes", args={})]
    v = validate_tasks(out(task("t_routes", "search_intercity_routes", "routes", origin={"lat": 1, "lng": 1},
                                destination={"lat": 2, "lng": 2}),
                           task("t_x", "get_timetable", "fact", "{{t_routes.candidates}}", mode="{{item.mode}}",
                                from_terminal_id="{{item.from_terminal.id}}", to_terminal_id="{{item.to_terminal.id}}",
                                date="2026-11-24")), STATE, REG, prev)
    assert v.rejected[0].reason == "작업 ID 중복" and [t.task_id for t in v.tasks] == ["t_x"]


def test_task_cap():
    from app.agents import plan_validator as PV
    v = validate_tasks(out(*[task(f"t{i}", "geocode_place", "fact", query="x") for i in range(PV.MAX_TASKS + 2)]),
                       STATE, REG)
    assert len(v.tasks) == PV.MAX_TASKS and len(v.rejected) == 2


# ---- 노드 ----

class FakeLLM:
    def __init__(self, items, log):
        self.items, self.log = items, log

    def with_structured_output(self, schema, method, include_raw, **kw):
        llm = self

        class R:
            def invoke(self, messages):
                llm.log.append((method, messages))
                item = llm.items.pop(0)
                if item == "bad":
                    return {"parsed": None, "parsing_error": ValueError("x")}
                return {"parsed": item, "parsing_error": None}
        return R()


def run_plan(state, items):
    log, events = [], []
    bus = EventBus()
    bus.subscribe(events.append)
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), registry=REG, extra={"llm_factory": lambda t: FakeLLM(items, log)})
    st = {**turn_reset(state.get("user_input", "")), **state}
    return plan(st, SimpleNamespace(context=ctx)), log, events


def decisions(events):
    return [e.payload["decision"] for e in events if e.type is EventType.LLM_DECISION]


def test_node_uses_llm_plan():
    llm_out = template_plan(STATE, [])
    llm_out.plan_reason = "LLM 이 고른 이유"
    upd, log, events = run_plan(STATE, [llm_out])
    assert upd["missing"] == [] and upd["plan_reason"] == "LLM 이 고른 이유"
    assert upd["new_task_ids"][:3] == ["t_venue", "t_home", "t_routes"] and len(upd["task_list"]) == 10
    assert decisions(events) == ["계획"]
    final = [e for e in events if e.type is EventType.LLM_DECISION][-1].payload
    assert final["source"] == "llm" and final["reason"] == "LLM 이 고른 이유"
    system = log[0][1][0][1]
    assert "search_intercity_routes" in system and "{{interview.date}}" in system   # Tool 명세·상태 참조 포함
    assert "재계획 1회째" not in system and "권장 순서" not in system   # 첫 계획엔 재계획 절 없음


def test_node_replaces_incomplete_llm_plan_with_template():
    upd, _, events = run_plan(STATE, [out(task("t_venue", "geocode_place", "venue_geocode", query="{{interview.place}}"))])
    assert "템플릿 대체" in decisions(events)
    assert {t["role"] for t in upd["task_list"]} >= set(ROUTE_ROLES)


def test_node_falls_back_to_template_when_llm_fails():
    upd, _, events = run_plan(STATE, ["bad", "bad"])
    assert decisions(events)[:3] == ["재시도", "사용자 확인", "템플릿 대체"]
    assert len(upd["new_task_ids"]) == 10


def test_node_reports_rejections_and_corrections():
    o = template_plan(STATE, [])
    o.tasks.append(task("t_bad", "book_ticket", "fact"))
    o.tasks[0].args[0].value = '"부산역"'
    upd, _, events = run_plan(STATE, [o])
    d = decisions(events)
    assert d.count("거부된 작업") == 1 and d.count("인자 교정") == 1
    assert upd["rejected_tasks"][0]["task_id"] == "t_bad"


def test_node_missing_goes_to_ask():
    upd, _, _ = run_plan({**STATE, "origin": None}, [template_plan({**STATE, "origin": ORIGIN}, [])])
    assert upd["missing"] == ["origin"]


def test_node_replan_emits_event_and_keeps_previous_tasks():
    first = validate_tasks(template_plan(STATE, []), STATE, REG).tasks
    st = {**STATE, "task_list": [t.view() for t in first], "replan_requested": True, "replan_count": 1,
          "replan_trigger": ["당일 이동 불가 — 10:40 도착"], "relax": ["출발을 05:24로 당기면 가능"]}
    llm_out = template_plan(st, first)
    upd, log, events = run_plan(st, [llm_out])
    assert upd["new_task_ids"] == ["t_out_prev", "t_lodging"] and len(upd["task_list"]) == 12
    [rp] = [e for e in events if e.type is EventType.REPLAN]
    assert rp.node == "plan" and rp.payload == {"count": 1, "trigger": ["당일 이동 불가 — 10:40 도착"],
                                                "strategy": "전날 이동 안 추가 (SPEC §5.4 ③)"}
    system = log[0][1][0][1]
    assert "재계획 1회째" in system and "10:40 도착" in system and "t_routes(routes)" in system


def test_node_replan_with_nothing_new_stops():
    first = validate_tasks(template_plan(STATE, []), STATE, REG).tasks
    st = {**STATE, "constraints": {"allow_overnight": False}, "task_list": [t.view() for t in first],
          "replan_requested": True, "replan_count": 1, "replan_trigger": ["x"]}
    upd, _, events = run_plan(st, [template_plan(st, first)])
    assert upd["new_task_ids"] == []                                       # → respond 로 (같은 판단을 되풀이하지 않음)
    assert [e.payload["strategy"] for e in events if e.type is EventType.REPLAN] == ["새로 시도할 방법 없음"]


def test_first_plan_defers_overnight_unless_user_allows():
    lodging = task("t_l", "search_lodging_area", "lodging_area", center={"lat": 37.5, "lng": 127.0})
    v = validate_tasks(out(lodging), STATE, REG)
    assert v.rejected[0].reason == "전날 이동은 당일 이동이 불가할 때 재계획에서 추가 (SPEC §5.4)"
    allowed = {**STATE, "constraints": {"allow_overnight": True}}
    assert [t.task_id for t in validate_tasks(out(lodging), allowed, REG).tasks] == ["t_l"]
    assert [t.task_id for t in validate_tasks(out(lodging), STATE, REG, replan=True).tasks] == ["t_l"]
