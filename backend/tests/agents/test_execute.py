"""execute 노드 (SPEC §5.1) — 참조 풀기·for_each·실패 후 계속·blocking, 녹화 S1 재생."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.agents.main_graph import AgentContext, turn_reset
from app.agents.nodes.execute import Unresolved, execute, resolve
from app.agents.nodes.plan import template_plan
from app.agents.plan_validator import validate_tasks
from app.config import ToolMode, get_settings
from app.events import EventBus, EventType, RunEmitter
from app.schemas.tasks import Task
from app.schemas.tool import ErrorCode, ToolResult
from app.tools.registry import default_registry as REG

STATE = {"intent": "PLAN_ROUTE", "user_input": "어떻게 가?",
         "interview": {"start_at": "2026-11-24T14:00:00+09:00", "end_at": "2026-11-24T15:00:00+09:00",
                       "address": "서울 강남구 테헤란로 212"},
         "origin": {"query": "반월당역", "source": "chat"}, "constraints": {}}


def entry(data, for_each=None, ok=True):
    res = {"ok": ok, "data": data} if ok else {"ok": False, "error": {"code": "NO_RESULT", "message": "x"}}
    if for_each:
        return {"for_each": for_each, "status": "ok", "items": [{"index": i, "result": {"ok": True, "data": d}}
                                                                for i, d in enumerate(data)]}
    return {"for_each": None, "status": "ok" if ok else "failed", "items": [{"index": None, "result": res}]}


# ---- 참조 풀기 ----

def test_resolve_task_item_and_nested():
    results = {"t_home": entry({"places": [{"name": "반월당역", "lat": 35.86, "lng": 128.59}]}),
               "t_out": entry([{"n": 1}, {"n": 2}], for_each="{{t_routes.candidates}}")}
    item = {"mode": "TRAIN", "from_terminal": {"id": 3900023, "lat": 35.87, "lng": 128.62}}
    args = {"from": "{{t_home.places.0}}", "to": "{{item.from_terminal}}", "mode": "{{item.mode}}",
            "nested": {"id": "{{item.from_terminal.id}}"}, "lit": 3, "second": "{{t_out.1.n}}"}
    got = resolve(args, results, item)
    assert got["from"]["lat"] == 35.86 and got["to"]["id"] == 3900023 and got["mode"] == "TRAIN"
    assert got["nested"] == {"id": 3900023} and got["lit"] == 3 and got["second"] == 2


@pytest.mark.parametrize("ref, why", [("{{t_x.a}}", "결과가 없음"), ("{{t_home.places.5}}", "찾지 못함"),
                                      ("{{t_fail.a}}", "실패해 값이 없음"), ("{{item.mode}}", "item 참조")])
def test_resolve_errors(ref, why):
    results = {"t_home": entry({"places": []}), "t_fail": entry(None, ok=False)}
    with pytest.raises(Unresolved, match=why):
        resolve(ref, results)


# ---- 가짜 레지스트리 ----

class FakeRegistry:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def invoke(self, name, args, settings=None):
        self.calls.append((name, args))
        return self.handler(name, args)


def run_exec(state, registry):
    events = []
    bus = EventBus()
    bus.subscribe(events.append)
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), registry=registry)
    st = {**turn_reset(""), **state}
    return execute(st, SimpleNamespace(context=ctx)), events


def plan_state(tasks: list[Task], **kw):
    return {**STATE, "task_list": [t.view() for t in tasks], "new_task_ids": [t.task_id for t in tasks], **kw}


def T(task_id, tool, role="fact", args=None, for_each=None, depends_on=None) -> Task:
    return Task(task_id=task_id, tool=tool, role=role, args=args or {}, for_each=for_each, depends_on=depends_on or [])


def ok(data, cached=False):
    return ToolResult.success(data, cached=cached)


def test_failure_skips_dependents_but_continues_others():
    reg = FakeRegistry(lambda n, a: ToolResult.failure(ErrorCode.NO_RESULT, "없음") if a.get("query") == "없는곳"
                       else ok({"places": [{"lat": 1.0, "lng": 2.0}]}))
    tasks = [T("a", "geocode_place", args={"query": "없는곳"}),
             T("b", "search_city_route", args={"from": "{{a.places.0}}", "to": {"lat": 1, "lng": 1}}, depends_on=["a"]),
             T("c", "geocode_place", args={"query": "강남역"})]
    upd, events = run_exec(plan_state(tasks), reg)
    r = upd["tool_results"]
    assert r["a"]["status"] == "failed" and r["a"]["reason"] == "NO_RESULT: 없음"
    assert r["b"]["status"] == "skipped" and r["b"]["reason"] == "앞 작업 실패: a"
    assert r["c"]["status"] == "ok"
    assert [c[0] for c in reg.calls] == ["geocode_place", "geocode_place"]
    assert upd["blocking_error"] is None                          # NO_RESULT 는 재계획 가능 → blocking 아님
    results = [e for e in events if e.type is EventType.TOOL_RESULT]
    assert [(e.payload["task_id"], e.payload["ok"], e.payload["error_code"]) for e in results] == [
        ("a", False, "NO_RESULT"), ("c", True, None)]


@pytest.mark.parametrize("code", [ErrorCode.MISSING_API_KEY, ErrorCode.AUTH_FAILED, ErrorCode.RATE_LIMITED])
def test_blocking_error_recorded_and_execution_continues(code):
    reg = FakeRegistry(lambda n, a: ToolResult.failure(code, "설정 필요") if n == "geocode_place" else ok({}))
    tasks = [T("a", "geocode_place", "venue_geocode", {"query": "x"}), T("b", "search_interview_mails", "mails")]
    upd, _ = run_exec(plan_state(tasks), reg)
    assert upd["blocking_error"]["code"] == code.value and upd["blocking_error"]["task_id"] == "a"
    assert upd["tool_results"]["b"]["status"] == "ok"            # 다른 작업은 계속


def test_ambiguous_keeps_candidates_for_question():
    cands = [{"name": "멀티캠퍼스 역삼"}, {"name": "멀티캠퍼스 선릉"}]
    reg = FakeRegistry(lambda n, a: ToolResult.failure(ErrorCode.AMBIGUOUS, "여러 곳", {"candidates": cands}))
    upd, _ = run_exec(plan_state([T("t_venue", "geocode_place", "venue_geocode", {"query": "멀티캠퍼스"})]), reg)
    assert upd["blocking_error"]["details"]["candidates"] == cands and upd["blocking_error"]["role"] == "venue_geocode"


def test_for_each_partial_and_labels():
    cands = [{"mode": "TRAIN", "from_terminal": {"id": 1, "name": "동대구"}, "to_terminal": {"id": 2, "name": "수서"}},
             {"mode": "EXPRESS_BUS", "from_terminal": {"id": 3, "name": "동대구고속"}, "to_terminal": {"id": 4, "name": "센트럴"}}]
    reg = FakeRegistry(lambda n, a: ok({"candidates": cands}) if n == "search_intercity_routes" else (
        ToolResult.failure(ErrorCode.NO_SERVICE, "운행 없음") if a["mode"] == "EXPRESS_BUS" else ok({"services": []})))
    tasks = [T("t_routes", "search_intercity_routes", "routes", {"origin": {"lat": 1, "lng": 1}, "destination": {"lat": 2, "lng": 2}}),
             T("t_out", "get_timetable", "outbound_timetable", {"mode": "{{item.mode}}", "from_terminal_id": "{{item.from_terminal.id}}",
               "to_terminal_id": "{{item.to_terminal.id}}", "date": "2026-11-24"}, "{{t_routes.candidates}}", ["t_routes"])]
    upd, events = run_exec(plan_state(tasks), reg)
    out = upd["tool_results"]["t_out"]
    assert out["status"] == "partial" and out["reason"] == "1/2 건 실패"
    assert [i["item_label"] for i in out["items"]] == ["TRAIN 동대구→수서", "EXPRESS_BUS 동대구고속→센트럴"]
    assert out["items"][0]["args"] == {"mode": "TRAIN", "from_terminal_id": 1, "to_terminal_id": 2, "date": "2026-11-24"}
    calls = [e.payload["task_id"] for e in events if e.type is EventType.TOOL_CALL]
    assert calls == ["t_routes", "t_out[0]", "t_out[1]"]


def test_unresolvable_item_path_fails_that_item_only():
    reg = FakeRegistry(lambda n, a: ok({"candidates": [{"mode": "TRAIN"}, {"mode": "TRAIN", "from_terminal": {"id": 1}}]})
                       if n == "search_intercity_routes" else ok({}))
    tasks = [T("t_routes", "search_intercity_routes"),
             T("t_x", "get_timetable", args={"mode": "{{item.mode}}", "from_terminal_id": "{{item.from_terminal.id}}",
                                             "to_terminal_id": 2}, for_each="{{t_routes.candidates}}", depends_on=["t_routes"])]
    upd, _ = run_exec(plan_state(tasks), reg)
    items = upd["tool_results"]["t_x"]["items"]
    assert items[0]["result"]["error"]["code"] == "INVALID_INPUT" and "인자를 채우지 못함" in items[0]["result"]["error"]["message"]
    assert items[1]["result"]["ok"] and len(reg.calls) == 2      # 실패한 원소는 Tool 을 부르지 않음


def test_same_call_once_per_turn():
    reg = FakeRegistry(lambda n, a: ok({"duration_min": 10}))
    leg = {"from": {"lat": 1.0, "lng": 1.0}, "to": {"lat": 2.0, "lng": 2.0}}
    upd, events = run_exec(plan_state([T("a", "search_city_route", args=leg), T("b", "search_city_route", args=leg)]), reg)
    assert len(reg.calls) == 1
    assert [e.payload["cached"] for e in events if e.type is EventType.TOOL_RESULT] == [False, True]


def test_previous_round_results_reused():
    reg = FakeRegistry(lambda n, a: ok({"x": 1}))
    a, b = T("a", "geocode_place", args={"query": "x"}), T("b", "geocode_place", args={"query": "y"})
    prev = {"a": {"task_id": "a", "for_each": None, "status": "ok", "items": [{"index": None, "result": {"ok": True, "data": {}}}]}}
    upd, _ = run_exec({**STATE, "task_list": [a.view(), b.view()], "new_task_ids": ["b"], "tool_results": prev}, reg)
    assert [c[1]["query"] for c in reg.calls] == ["y"] and set(upd["tool_results"]) == {"a", "b"}


def test_empty_for_each_skipped():
    reg = FakeRegistry(lambda n, a: ok({"candidates": []}))
    tasks = [T("t_routes", "search_intercity_routes"),
             T("t_out", "get_timetable", args={"mode": "{{item.mode}}"}, for_each="{{t_routes.candidates}}", depends_on=["t_routes"])]
    upd, _ = run_exec(plan_state(tasks), reg)
    assert upd["tool_results"]["t_out"]["status"] == "skipped" and upd["tool_results"]["t_out"]["reason"] == "반복할 원소가 없음"


# ---- 녹화 S1 재생 (실제 Tool, replay 모드) ----

def test_s1_template_plan_runs_on_recorded_fixtures(tmp_path):
    from app.db import init_db
    settings = dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, kakao_rest_api_key="x", odsay_api_key="x",
                                   db_path=tmp_path / "t.db")
    init_db(settings.db_path)
    v = validate_tasks(template_plan(STATE, []), STATE, REG)
    events = []
    bus = EventBus()
    bus.subscribe(events.append)
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), registry=REG, settings=settings)
    st = {**turn_reset(""), **plan_state(v.tasks)}
    upd = execute(st, SimpleNamespace(context=ctx))
    r = upd["tool_results"]
    assert upd["blocking_error"] is None
    assert {k: e["status"] for k, e in r.items()} == {k: "ok" for k in r}     # 녹화로 전부 재생됨
    n = len(r["t_routes"]["items"][0]["result"]["data"]["candidates"])
    assert n == 4 and all(len(r[k]["items"]) == n for k in ("t_out", "t_in", "t_access", "t_egress", "t_back_access",
                                                            "t_back_egress"))
    first = r["t_out"]["items"][0]
    assert first["item_label"] == "TRAIN 동대구→수서" and first["result"]["data"]["services"]
    inbound = r["t_in"]["items"][0]["args"]
    assert (inbound["from_terminal_id"], inbound["to_terminal_id"]) == (first["args"]["to_terminal_id"],
                                                                        first["args"]["from_terminal_id"])
    assert sum(e.type is EventType.TOOL_CALL for e in events) == 3 + 6 * n + 1     # geocode 2 + 도시 간 1 + 후보별 6 + 일정 조회 1
    assert "KEYVALUE" not in str([e.payload for e in events])
