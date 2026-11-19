"""그래프 조립 (SPEC §5.1, §5.4, §5.5) — 가짜 노드로 흐름만 검사."""
from __future__ import annotations

from typing import Any

import pytest

from app.agents.main_graph import (FALLBACK_ANSWER, MAX_REPLAN, MEMORY_KEYS, Nodes, build_graph, request_replan,
                                   route_after_judge, run_turn)
from app.events import EventBus, EventType


class Fake:
    """노드 호출 순서를 기록하는 가짜 노드 묶음. 시나리오별로 동작을 바꾼다."""

    def __init__(self, intent="PLAN_ROUTE", missing=None, satisfied_at=None, tasks=True, blocking=None,
                 boom=None):
        self.intent, self.missing, self.satisfied_at = intent, missing or [], satisfied_at
        self.tasks, self.blocking, self.boom = tasks, blocking, boom
        self.calls: list[str] = []
        self.seen: list[dict[str, Any]] = []

    def _hit(self, name, state):
        self.calls.append(name)
        if self.boom == name:
            raise RuntimeError("boom")

    def analyze(self, state, runtime):
        self._hit("analyze", state)
        self.seen.append({k: state.get(k) for k in ("interview", "task_list", "replan_count", "answer")})
        upd = {"intent": self.intent, "intent_reason": "test", "missing": list(self.missing)}
        if state.get("interview") is None:
            upd["interview"] = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00"}
        return upd

    def plan(self, state, runtime):
        self._hit("plan", state)
        if state.get("replan_requested"):
            runtime.context.emitter.replan("plan", count=state["replan_count"], trigger=state["replan_trigger"],
                                           strategy="전날 이동 안 추가")
        tid = f"t{len(self.calls)}"
        return {"task_list": [{"task_id": tid, "tool": "geocode_place"}] if self.tasks else [],
                "new_task_ids": [tid] if self.tasks else [], "plan_reason": "test"}

    def execute(self, state, runtime):
        self._hit("execute", state)
        return {"tool_results": {"t1": {"tool": "geocode_place", "result": {"ok": True}}},
                "blocking_error": self.blocking}

    def judge(self, state, runtime):
        self._hit("judge", state)
        n = self.calls.count("judge")
        ok = self.satisfied_at is not None and n >= self.satisfied_at
        upd = {"satisfied": ok, "route_options": [{"option_id": "x"}] if ok else []}
        upd.update(request_replan(state, ok, ["당일 이동 불가"]))
        return upd

    def respond(self, state, runtime):
        self._hit("respond", state)
        return {"answer": f"{state.get('intent')}|{state.get('satisfied')}|{state.get('replan_count')}"}

    def nodes(self):
        return Nodes(self.analyze, self.plan, self.execute, self.judge, self.respond)


def run(fake: Fake, text="어떻게 가?", session="s_1", graph=None, bus=None):
    graph = graph or build_graph(fake.nodes())
    bus = bus if bus is not None else EventBus()
    got = []
    bus.subscribe(got.append)
    res = run_turn(graph, session, text, bus=bus)
    return res, got


def test_small_talk_skips_plan():
    f = Fake(intent="SMALL_TALK")
    res, events = run(f, "안녕, 이거 어떻게 써?")
    assert f.calls == ["analyze", "respond"]                 # S5: plan 미통과
    assert not any(e.node == "plan" for e in events)


def test_missing_info_asks_before_tools():
    f = Fake(intent="PARSE_NOTICE", missing=["interview_time"])
    run(f)
    assert f.calls == ["analyze", "respond"]                 # S6: Tool 호출 없이 되묻기


def test_satisfied_first_round():
    f = Fake(satisfied_at=1)
    res, events = run(f)
    assert f.calls == ["analyze", "plan", "execute", "judge", "respond"]
    assert res.answer == "PLAN_ROUTE|True|0"
    assert not any(e.type is EventType.REPLAN for e in events)
    starts = [e.node for e in events if e.type is EventType.NODE_START]
    assert starts == ["analyze", "analyze_post", "plan", "execute", "judge", "respond"]   # analyze_post 는 기본 통과
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    analyze_end = next(e for e in events if e.type is EventType.NODE_END and e.node == "analyze")
    assert analyze_end.payload["intent"] == "PLAN_ROUTE" and analyze_end.payload["reason"] == "test"
    plan_end = next(e for e in events if e.type is EventType.NODE_END and e.node == "plan")
    assert plan_end.payload["task_list"][0]["tool"] == "geocode_place"


def test_replan_once_then_satisfied():
    f = Fake(satisfied_at=2)                                 # S2 흐름
    res, events = run(f)
    assert f.calls == ["analyze", "plan", "execute", "judge", "plan", "execute", "judge", "respond"]
    replans = [e for e in events if e.type is EventType.REPLAN]
    assert len(replans) == 1 and replans[0].node == "plan"
    assert replans[0].payload == {"count": 1, "trigger": ["당일 이동 불가"], "strategy": "전날 이동 안 추가"}
    assert res.answer == "PLAN_ROUTE|True|1"


def test_replan_stops_at_cap():
    f = Fake(satisfied_at=None)                              # S3: 끝까지 불충족
    res, events = run(f)
    assert f.calls.count("plan") == 1 + MAX_REPLAN and f.calls[-1] == "respond"
    assert [e.payload["count"] for e in events if e.type is EventType.REPLAN] == [1, 2, 3]
    assert res.answer == f"PLAN_ROUTE|False|{MAX_REPLAN}"


def test_blocking_error_does_not_replan():
    f = Fake(satisfied_at=None, blocking={"code": "MISSING_API_KEY", "tool": "geocode_place"})
    run(f)
    assert f.calls == ["analyze", "plan", "execute", "judge", "respond"]   # S4: 바로 안내


def test_empty_task_list_goes_to_respond():
    f = Fake(tasks=False)
    run(f)
    assert f.calls == ["analyze", "plan", "respond"]


def test_route_guard_even_if_judge_misbehaves():
    assert route_after_judge({"satisfied": False, "replan_requested": True, "replan_count": MAX_REPLAN + 1}) == "respond"
    assert route_after_judge({"satisfied": False, "replan_requested": True, "replan_count": 1}) == "plan"
    assert route_after_judge({"satisfied": False, "replan_requested": False, "replan_count": 0}) == "respond"


def test_request_replan_counts_and_caps():
    assert request_replan({"replan_count": 0}, False, ["x"])["replan_count"] == 1
    capped = request_replan({"replan_count": MAX_REPLAN}, False, ["x"])
    assert capped == {"replan_requested": False, "replan_count": MAX_REPLAN, "replan_trigger": ["x"]}
    assert request_replan({"replan_count": 0}, True, [])["replan_requested"] is False
    assert request_replan({"replan_count": 0, "blocking_error": {"code": "MISSING_API_KEY"}}, False, [])[
        "replan_requested"] is False


@pytest.mark.parametrize("node", ["analyze", "plan", "execute", "judge"])
def test_node_exception_goes_to_respond(node):
    f = Fake(satisfied_at=1, boom=node)
    res, events = run(f)
    assert f.calls[-1] == "respond"
    assert res.state["error"] == {"node": node, "code": "NODE_ERROR", "message": "RuntimeError"}
    err = [e for e in events if e.type is EventType.ERROR]
    assert len(err) == 1 and err[0].node == node and "boom" not in str(err[0].payload)
    if node != "judge":
        assert "judge" not in f.calls[f.calls.index(node) + 1:-1]


def test_respond_exception_still_answers():
    f = Fake(intent="SMALL_TALK", boom="respond")
    res, _ = run(f)
    assert res.answer == FALLBACK_ANSWER


def test_memory_kept_and_turn_values_reset():
    f = Fake(satisfied_at=None)
    graph = build_graph(f.nodes())
    run(f, "어떻게 가?", graph=graph)
    run(f, "전날 가긴 싫어", graph=graph)
    first, second = f.seen[0], f.seen[1]
    assert first["interview"] is None
    assert second["interview"]["company"] == "가나전자"            # 맥락 유지 (FR-10)
    assert second["task_list"] == [] and second["replan_count"] == 0 and second["answer"] is None  # 턴 값 초기화
    assert "interview" in MEMORY_KEYS and "tool_results" not in MEMORY_KEYS


def test_sessions_isolated():
    f = Fake(intent="SMALL_TALK")
    graph = build_graph(f.nodes())
    run(f, session="s_a", graph=graph)
    run(f, session="s_b", graph=graph)
    assert f.seen[1]["interview"] is None                       # 다른 세션은 맥락을 공유하지 않음


def test_same_answer_without_logging_subscriber():
    """FR-12 확인 기준: 구독자 유무와 상관없이 응답이 같다."""
    from app.agents.main_graph import run_turn as rt
    f1, f2 = Fake(satisfied_at=2), Fake(satisfied_at=2)
    bus = EventBus()
    bus.subscribe(lambda e: (_ for _ in ()).throw(RuntimeError("subscriber down")))   # 망가진 구독자
    a = rt(build_graph(f1.nodes()), "s_1", "어떻게 가?", bus=bus)
    b = rt(build_graph(f2.nodes()), "s_1", "어떻게 가?", bus=None)
    assert a.answer == b.answer and f1.calls == f2.calls
