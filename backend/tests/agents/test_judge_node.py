"""judge 노드 (SPEC §5.1~5.4) — 녹화 S1~S3 를 템플릿 계획 → execute → judge 로 재생 + 손으로 만든 결과."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.agents.main_graph import MAX_REPLAN, AgentContext, turn_reset
from app.agents.nodes.analyze import interview_from_fields
from app.agents.nodes.execute import execute
from app.agents.nodes.judge import build_input, collect_routes, filter_mode, judge
from app.agents.nodes.plan import template_plan
from app.agents.plan_validator import validate_tasks
from app.config import ToolMode, get_settings
from app.events import RunEmitter
from app.schemas.extract import InterviewFields, Quoted
from app.schemas.tasks import Task
from app.tools.registry import default_registry as REG

ORIGIN = {"query": "반월당역", "source": "chat"}
VENUE = "서울 강남구 테헤란로 212"


def state_for(start, end=None, constraints=None, intent="PLAN_ROUTE"):
    return {**turn_reset("어떻게 가?"), "intent": intent, "origin": dict(ORIGIN),
            "interview": {"start_at": f"2026-11-24T{start}:00+09:00",
                          "end_at": f"2026-11-24T{end}:00+09:00" if end else None, "address": VENUE},
            "constraints": constraints or {}}


def ctx(settings_row=None):
    s = dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, kakao_rest_api_key="x", odsay_api_key="x")
    return SimpleNamespace(context=AgentContext(emitter=RunEmitter(None, "s_1"), registry=REG, settings=s,
                                                extra={"settings_loader": lambda: settings_row}))


def round_(state, rt):
    """plan(템플릿) → execute → judge 한 라운드. 상태 갱신을 합쳐 돌려준다."""
    prev = [Task.model_validate(t) for t in state.get("task_list") or []]
    v = validate_tasks(template_plan(state, prev), state, REG, prev)
    state = {**state, "task_list": [t.view() for t in prev + v.tasks], "new_task_ids": [t.task_id for t in v.tasks]}
    if not v.tasks:
        return state, False
    state = {**state, **execute(state, rt)}
    return {**state, **judge(state, rt)}, True


def kinds(state):
    return [o["kind"] for o in state["route_options"]]


# ---- 녹화 S1~S3 ----

def test_s1_same_day_with_return():
    rt = ctx()
    st, _ = round_(state_for("14:00", "15:00", {"budget_krw": 120000}), rt)
    assert st["satisfied"] and st["replan_requested"] is False and st["replan_count"] == 0
    same = st["route_options"][0]
    assert same["kind"] == "SAME_DAY" and same["outbound"]["service"] == "KTX 392 10:20발"
    assert same["outbound"]["deadline"].endswith("13:15:00+09:00")              # 14:00 − 45분
    assert same["return"]["service"] == "KTX 341 15:51발"                        # 15시 이후 첫 편
    assert same["cost"]["round_trip_krw"] == 81100 and same["budget"]["status"] == "WITHIN"
    assert same["detail"]["option_id"] == same["option_id"]
    assert st["judge_basis"]["routes_compared"] == 4 and st["judge_basis"]["budget_krw"] == 120000
    assert st["interview"]["lat"] and st["origin"]["lat"]                         # 좌표를 맥락에 저장


def test_s2_replans_into_overnight():
    rt = ctx()
    st, _ = round_(state_for("09:00", constraints={"earliest_departure": "07:30", "budget_krw": 150000}), rt)
    assert not st["satisfied"] and st["replan_requested"] and st["replan_count"] == 1
    assert any("당일 이동 불가" in t for t in st["replan_trigger"])
    st, ran = round_(st, rt)                                                    # 재계획: 전날 시간표 추가
    assert ran and st["satisfied"] and st["replan_requested"] is False
    ov = next(o for o in st["route_options"] if o["kind"] == "OVERNIGHT")
    assert ov["route"] == "TRAIN 서대구→수서" and ov["cost"]["round_trip_krw"] == 80600
    assert ov["budget"]["lodging_cap_krw"] == 69400
    assert st["replan_count"] == 1


def test_s3_stops_when_nothing_new():
    rt = ctx()
    st, _ = round_(state_for("08:00", constraints={"earliest_departure": "08:00", "allow_overnight": False}), rt)
    assert not st["satisfied"] and st["replan_requested"] and st["replan_count"] == 1
    st, ran = round_({**st}, rt)
    assert not ran                                                              # 새 작업 없음 → respond 로
    assert any("전날 이동을 허용하면" in x for x in st["relax"])


def test_settings_fill_buffer_and_budget():
    rt = ctx({"arrival_buffer_min": 60, "transfer_buffer_min": 10, "budget_krw": 100000})
    st, _ = round_(state_for("14:00", "15:00"), rt)
    assert st["judge_basis"]["arrival_buffer_min"] == 60 and st["judge_basis"]["budget_krw"] == 100000
    assert st["route_options"][0]["outbound"]["deadline"].endswith("13:00:00+09:00")


# ---- 손으로 만든 결과 ----

def res_ok(data):
    return {"ok": True, "data": data}


def res_err(code):
    return {"ok": False, "error": {"code": code, "message": "x"}}


CAND = {"mode": "TRAIN", "from_terminal": {"id": 1, "name": "동대구"}, "to_terminal": {"id": 2, "name": "수서"}}
LEG = res_ok({"duration_min": 10, "fare_krw": 1500, "legs": [{"mode": "SUBWAY"}]})
TT = res_ok({"services": [{"service_no": "1", "train_or_bus_type": "KTX", "seat_class": "KTX",
                           "depart_at": "2026-11-24T10:00:00+09:00", "arrive_at": "2026-11-24T11:45:00+09:00",
                           "fare_krw": 40000}]})


def results(**over):
    def fe(role, r):
        return {"task_id": role, "role": role, "for_each": "{{t_routes.candidates}}", "status": "ok",
                "items": [{"index": 0, "result": r}]}
    base = {"routes": {"task_id": "t_routes", "role": "routes", "for_each": None, "status": "ok",
                       "items": [{"index": None, "result": res_ok({"same_city": False, "candidates": [CAND],
                                                                   "excluded": []})}]}}
    for role in ("outbound_timetable", "inbound_timetable", "access", "egress", "back_access", "back_egress"):
        base[role] = fe(role, over.get(role, TT if "timetable" in role else LEG))
    if "routes" in over:
        base["routes"]["items"][0]["result"] = over["routes"]
    return base


def test_collect_complete_route():
    routes, excluded, _ = collect_routes(results())
    assert len(routes) == 1 and excluded == [] and routes[0].outbound[0].fare_krw == 40000
    assert routes[0].outbound_prev_day is None


def test_missing_leg_excludes_route_with_reason():
    routes, excluded, _ = collect_routes(results(back_egress=res_err("UPSTREAM_ERROR")))
    assert routes == [] and "귀가 도착 터미널 → 집 시내 경로를 확인하지 못함 (UPSTREAM_ERROR: x)" in excluded[0]["reason"]


def test_no_service_is_empty_list_but_error_excludes():
    routes, _, _ = collect_routes(results(inbound_timetable=res_err("NO_SERVICE")))
    assert routes[0].inbound == []                                      # 귀가편 없음 → judge 가 표시
    routes, excluded, _ = collect_routes(results(inbound_timetable=res_err("TIMEOUT")))
    assert routes == [] and "귀가편 시간표를 확인하지 못함" in excluded[0]["reason"]


def test_routes_failed_or_same_city():
    _, ex, _ = collect_routes(results(routes=res_err("NO_RESULT")))
    assert "도시 간 후보를 확인하지 못함" in ex[0]["reason"]
    _, ex, info = collect_routes(results(routes=res_ok({"same_city": True, "candidates": [], "excluded": []})))
    assert info["same_city"] and ex == []        # 같은 도시는 제외 사유가 아니다 — judge 가 시내 경로로 안을 만든다


def test_filter_mode():
    routes, _, _ = collect_routes(results())
    assert filter_mode(routes, "TRAIN") == (routes, [])
    keep, notes = filter_mode(routes, "BUS")
    assert keep == routes and "모든 수단으로 비교" in notes[0]


def test_build_input_constraints():
    st = state_for("09:00", "10:00", {"earliest_departure": "07:30", "max_transfers": 1, "prefer_cheap": True,
                                      "allow_overnight": False, "budget_krw": None})
    inp = build_input(st, {"budget_krw": 90000, "arrival_buffer_min": 30}, None)
    assert inp.constraints.earliest_departure.isoformat() == "2026-11-24T07:30:00+09:00"
    assert inp.constraints.max_transfers == 1 and inp.constraints.prefer_cheap
    assert inp.budget_krw is None                         # 대화에서 예산을 지움(None) → 설정 예산을 쓰지 않음
    assert inp.buffers.arrival_min == 30 and inp.allow_overnight is False and inp.schedule_events == []


@pytest.mark.parametrize("intent", ["PARSE_NOTICE", "FETCH_MAIL", "FACT_QUERY"])
def test_non_route_intents_skip_judgement(intent):
    upd = judge({**state_for("14:00", intent=intent), "tool_results": {}}, ctx())
    assert upd["satisfied"] is True and upd["route_options"] == [] and upd["replan_requested"] is False


def test_blocking_error_no_replan():
    st = {**state_for("14:00"), "tool_results": results(), "blocking_error": {"code": "MISSING_API_KEY"}}
    upd = judge(st, ctx())
    assert upd["satisfied"] is False and upd["replan_requested"] is False


def test_replan_capped():
    st = {**state_for("08:00", constraints={"earliest_departure": "12:00"}), "tool_results": results(),
          "replan_count": MAX_REPLAN}
    upd = judge(st, ctx())
    assert upd["satisfied"] is False and upd["replan_requested"] is False and upd["replan_count"] == MAX_REPLAN


def test_place_change_drops_old_coords():
    base = {"address": VENUE, "lat": 37.5, "lng": 127.0, "resolved_name": "x", "start_at": "2026-11-24T14:00:00+09:00"}
    blank = {k: Quoted(value=None, source_quote=None) for k in InterviewFields.model_fields}
    iv, _ = interview_from_fields(InterviewFields(**{**blank, "address": Quoted(value="서울 중구 세종대로 110",
                                                                                  source_quote="세종대로 110")}),
                                  "장소가 서울 중구 세종대로 110 으로 바뀌었습니다", base)
    assert "lat" not in iv and "resolved_name" not in iv and iv["address"] == "서울 중구 세종대로 110"
    same, _ = interview_from_fields(InterviewFields(**{**blank, "address": Quoted(value=VENUE, source_quote=VENUE)}),
                                    VENUE, base)
    assert same["lat"] == 37.5                               # 같은 장소면 좌표 유지
