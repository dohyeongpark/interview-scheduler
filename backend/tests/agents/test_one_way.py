"""편도 (trip_type=ONE_WAY) [결정 2026-11-19]: 기본은 왕복, 대화로 편도로 바꾸면 귀가 작업을 만들지 않고
비용·예산은 가는 편만. 다시 '왕복으로' 하면 돌아온다. 선호는 그 대화(세션)에서만 유지."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.agents.judge_options import BudgetStatus, budget_verdict
from app.agents.judge_rules import CityLeg, ReturnStatus, Service, one_way_return, round_trip_cost
from app.agents.nodes.plan import ROUTE_ROLES, route_roles, template_plan
from app.agents.plan_validator import validate_tasks
from app.main import create_app
from app.schemas.extract import IntentOutput
from app.schemas.tasks import RETURN_ROLES, TaskListOutput, is_one_way

INTERCITY_RETURN = {"inbound_timetable", "back_access", "back_egress"}   # 도시 간 안의 귀가 작업
from app.tools.registry import default_registry
from tests.agents.test_agent_e2e import S1, agent_for
from tests.agents.test_analyze import cons, intent
from tests.api.test_chat_api import S1_TEXT

S1_MSG = "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"
STATE = {"intent": "PLAN_ROUTE", "interview": {"date": "2026-11-24", "address": "서울 강남구 테헤란로 212",
                                                "start_at": "2026-11-24T14:00:00+09:00"},
         "origin": {"query": "반월당역"}}


def roles_run(state):
    return {e.get("role") for e in (state.get("tool_results") or {}).values()}


def test_is_one_way_defaults_to_round():
    assert not is_one_way(None) and not is_one_way({}) and not is_one_way({"trip_type": None})
    assert not is_one_way({"trip_type": "ROUND"}) and is_one_way({"trip_type": "ONE_WAY"})


def test_template_and_validator_drop_return_roles():
    one = {**STATE, "constraints": {"trip_type": "ONE_WAY"}}
    assert set(route_roles(STATE)) == set(ROUTE_ROLES)
    assert set(route_roles(one)) == set(ROUTE_ROLES) - RETURN_ROLES
    assert not RETURN_ROLES & {t.role for t in template_plan(one, []).tasks}
    full = template_plan(STATE, [])                       # LLM 이 왕복 작업을 그대로 냈다고 가정
    v = validate_tasks(TaskListOutput(tasks=full.tasks, plan_reason="x", strategy=None), one, default_registry, [])
    assert not RETURN_ROLES & {t.role for t in v.tasks}
    assert {r.reason for r in v.rejected} == {"편도로 계산하므로 귀가 작업은 버림"} and len(v.rejected) == 3


def test_one_way_cost_and_budget():
    svc = Service.model_validate({"service_type": "KTX", "service_no": "392", "depart_at": "2026-11-24T10:20:00+09:00",
                                  "arrive_at": "2026-11-24T12:03:00+09:00", "fare_krw": 37500})
    leg = CityLeg(duration_min=14, rides=1, fare_krw=1500)
    cost = round_trip_cost(svc, leg, leg, one_way_return(), None, None)
    assert cost.outbound_krw == 40500 and cost.round_trip_krw == 40500 and cost.return_krw is None
    assert len(cost.items) == 3 and cost.pending == []
    v = budget_verdict(cost, 30000, with_lodging=False, one_way=True)
    assert v.status is BudgetStatus.OVER and v.message == "편도 40,500원 / 예산 30,000원 (10,500원 초과)"
    assert budget_verdict(cost, 120000, with_lodging=True, one_way=True).message.startswith("편도 40,500원 → 숙소는 1박")


def test_s1_round_then_one_way_then_round():
    qs = S1()
    qs[IntentOutput] += [intent("ADJUST", constraints=cons(trip_type="ONE_WAY")),
                         intent("ADJUST", constraints=cons(trip_type="ROUND"))]
    a, events = agent_for(qs)

    first = a.turn("s_oneway", S1_MSG).state
    assert first["response"]["recommended"]["return"]["service"] == "KTX 341 15:51발"
    assert INTERCITY_RETURN <= roles_run(first)

    one = a.turn("s_oneway", "끝나고 서울에서 약속 있어서 가는 것만 알려줘").state
    assert one["constraints"]["trip_type"] == "ONE_WAY" and one["constraints"]["budget_krw"] == 120000   # 다른 제약은 유지
    assert not RETURN_ROLES & roles_run(one)                                                          # 귀가 조회 안 함
    rec = one["response"]["recommended"]
    assert rec["return"]["status"] == "NOT_NEEDED" and rec["return"]["service"] is None
    assert rec["outbound"]["service"] == "KTX 392 10:20발"                                          # 가는 편은 그대로
    assert rec["cost"]["round_trip_krw"] == rec["cost"]["outbound_krw"] == 40550
    assert rec["budget"]["message"] == "편도 40,550원 / 예산 120,000원"
    assert [lk["leg"] for lk in rec["links"]] == ["가는 편"] and rec["timeline_return"] == []
    assert "편도로 계산" in one["response"]["basis"]["trip_rule"]
    assert "귀가편: 편도로 계산해 정하지 않았습니다" in one["answer"] and "- 편도 40,550원" in one["answer"]
    assert all("귀가" not in e["reason"] for e in one["excluded"])                                  # 귀가 없음으로 제외 안 함

    back = a.turn("s_oneway", "역시 왕복으로 봐줘").state
    assert back["response"]["recommended"]["return"]["service"] == "KTX 341 15:51발"
    assert back["response"]["recommended"]["cost"]["round_trip_krw"] == 81100

    qs[IntentOutput].append(S1()[IntentOutput][0])
    fresh = a.turn("s_other", S1_MSG).state
    assert fresh["constraints"].get("trip_type") is None and INTERCITY_RETURN <= roles_run(fresh)       # 새 대화는 왕복


def test_save_one_way_plan_has_no_return():
    qs = S1()
    qs[IntentOutput].append(intent("ADJUST", constraints=cons(trip_type="ONE_WAY")))
    agent, _ = agent_for(qs)
    c = TestClient(create_app(agent.settings, agent=agent, validate=False))
    with c:
        sid = c.post("/api/chat", json={"message": S1_TEXT}).json()["session_id"]
        chat = c.post("/api/chat", json={"session_id": sid, "message": "편도로 바꿔줘"}).json()
        assert chat["route_options"][0]["return"]["status"] == ReturnStatus.NOT_NEEDED.value
        r = c.post("/api/plans", json={"session_id": sid, "interview_id": chat["interview_id"],
                                       "route_option_id": chat["route_options"][0]["option_id"]})
    p = r.json()["plan"]
    assert r.status_code == 201 and p["return_legs"] is None and p["return_depart_at"] is None
    assert p["return_arrive_at"] is None and p["return_cost_krw"] is None
    assert p["round_trip_cost_krw"] == p["outbound_cost_krw"] == 40550 and p["over_budget"] is False
