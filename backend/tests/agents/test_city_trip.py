"""같은 도시 안 이동 (SPEC §5.3 시내 이동) [사용 후 수정 2026-11-20]: ODsay 가 구미→대구를 시내로 답하던 문제와,
진짜 같은 도시일 때 '시내 이동만 필요 — 범위 밖'으로 끝나던 문제."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.agents.city_trip import CITY_SAFETY_MIN, build_city_option
from app.agents.judge_options import BudgetStatus
from app.agents.links import build_citymap_link
from app.agents.nodes.judge import judge
from app.agents.nodes.plan import ROLE_TEMPLATES, routes_same_city, template_plan
from app.agents.nodes.respond import build_response, option_card
from app.agents.plan_validator import validate_tasks
from app.config import TZ
from app.db import init_db
from app.repositories import interviews as iv_repo
from app.repositories import plans as plan_repo
from tests.agents.test_judge_node import REG, ctx, state_for

HOME = {"lat": 35.8797, "lng": 128.6285}
VENUE = {"lat": 35.8714, "lng": 128.7014}
BUS = {"mode": "BUS", "name": "급행1", "duration_min": 55}
OUT = {"duration_min": 55, "transfers": 1, "fare_krw": 1500, "legs": [BUS]}
BACK = {"duration_min": 60, "transfers": 1, "fare_krw": 1550, "legs": [BUS]}


def k(day: str, hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2026-11-{day}T{hhmm}:00").replace(tzinfo=TZ)


def option(**over):
    args = dict(start=k("25", "15:00"), end=k("25", "17:00"), arrival_min=45, earliest=None, max_transfers=None, budget_krw=200000,
                one_way=False, out=OUT, back=BACK, home=HOME, venue=VENUE)
    return build_city_option(**{**args, **over})


def hm(iso_text: str) -> str:
    return iso_text[11:16]


# ---- 계산 ----

def test_times_follow_deadline_travel_time_and_safety_margin():
    o = option()
    ob = o["outbound"]
    assert hm(ob["deadline"]) == "14:15"                                         # 15:00 − 도착 여유 45분
    assert hm(ob["venue_arrive_at"]) == "14:05" and ob["slack_min"] == CITY_SAFETY_MIN == 10
    assert hm(ob["home_depart_at"]) == "13:10"                                   # 14:05 − 소요 55분
    assert o["return"]["status"] == "SELECTED" and hm(o["return"]["home_arrive_at"]) == "18:00"   # 종료 17:00 + 귀가 60분
    assert (o["kind"], o["mode"], o["route"], o["outbound"]["service"]) == ("SAME_DAY", "CITY", "CITY 집→면접장", "시내 대중교통")


def test_cost_and_budget_round_trip():
    o = option()
    assert o["cost"] == {"round_trip_krw": 3050, "outbound_krw": 1500, "return_krw": 1550, "pending": []}
    assert o["budget"]["status"] == BudgetStatus.WITHIN.value and o["budget"]["message"] == "왕복 3,050원 / 예산 200,000원"
    assert option(budget_krw=3000)["budget"]["status"] == BudgetStatus.OVER.value
    assert option(budget_krw=None)["budget"]["status"] == BudgetStatus.NO_BUDGET.value


def test_one_way_costs_only_the_outbound_and_has_no_return():
    o = option(one_way=True)
    assert o["return"]["status"] == "NOT_NEEDED" and o["return"]["home_arrive_at"] is None
    assert o["cost"]["round_trip_krw"] == 1500 and o["cost"]["return_krw"] is None
    assert o["budget"]["message"] == "편도 1,500원 / 예산 200,000원"
    assert o["detail"]["city"]["return_legs"] is None and o["map"]["points"][0]["times"] == [{"label": "출발", "at": o["outbound"]["home_depart_at"]}]


def test_unknown_end_has_no_return_time_and_notes_it():
    o = option(end=None)
    assert o["return"]["status"] == "END_UNKNOWN" and o["return"]["home_arrive_at"] is None
    assert any("종료 시각을 몰라" in n for n in o["notes"]) and o["cost"]["round_trip_krw"] == 3050


def test_missing_back_route_estimates_with_outbound_duration():
    o = option(back=None)
    assert hm(o["return"]["home_arrive_at"]) == "17:55" and o["cost"]["return_krw"] == 1500


def test_missing_fare_defers_budget_instead_of_inventing():
    o = option(out={**OUT, "fare_krw": None})
    assert o["cost"]["round_trip_krw"] is None and o["cost"]["pending"] and o["budget"]["status"] == BudgetStatus.PENDING.value


def test_walking_only_route_is_called_walk():
    o = option(out={"duration_min": 12, "transfers": 0, "fare_krw": 0, "legs": [{"mode": "WALK", "duration_min": 12}]})
    assert o["outbound"]["service"] == "도보" and o["cost"]["outbound_krw"] == 0


def test_constraint_violations_are_noted_not_hidden():
    o = option(earliest=k("25", "13:30"), max_transfers=0)
    assert any("희망 출발 시각 13:30보다 20분 일찍" in n for n in o["notes"])
    assert any("환승 1회가 상한 0회를 넘습니다" in n for n in o["notes"])


def test_map_has_home_and_venue_with_times():
    m = option()["map"]
    assert [p["name"] for p in m["points"]] == ["집", "면접장"] and m["lines"] == [{"style": "city", "a": 0, "b": 1}]
    assert [t["label"] for t in m["points"][0]["times"]] == ["출발", "도착"] and m["points"][1]["times"][0]["label"] == "도착"
    assert option(home={})["map"] is None


# ---- 링크 ----

def test_kakaomap_link_has_both_coordinates():
    lk = build_citymap_link(HOME, VENUE, "2026-11-25T13:10:00+09:00")
    assert lk["provider"] == "KAKAOMAP" and lk["label"] == "카카오맵에서 길찾기" and lk["opens"] == "LIST"
    assert lk["url"] == ("https://map.kakao.com/link/by/traffic/%EC%A7%91,35.8797,128.6285/"
                         "%EB%A9%B4%EC%A0%91%EC%9E%A5,35.8714,128.7014")
    assert lk["conditions"] == "집 → 면접장 · 2026-11-25(수) 13:10 출발 기준 · 대중교통"


def test_card_for_city_option_has_map_link_and_no_train_links():
    card = option_card(option())
    assert [l["provider"] for l in card["links"]] == ["KAKAOMAP"] and card["links"][0]["leg"] == "길찾기"
    assert card["map"] is not None and card["outbound"]["home_depart"] == "13:10" and card["return"]["home_arrive"] == "18:00"


# ---- 판단·계획 흐름 ----

def routes_result(same_city=True):
    return {"t_routes": {"tool": "search_intercity_routes", "role": "routes", "for_each": None, "status": "done", "reason": None,
                         "items": [{"index": None, "item_label": None, "args": {},
                                    "result": {"ok": True, "data": {"same_city": same_city, "candidates": [], "excluded": []}}}]}}


def city_result(task_id, role, data):
    return {task_id: {"tool": "search_city_route", "role": role, "for_each": None, "status": "done", "reason": None,
                      "items": [{"index": None, "item_label": None, "args": {}, "result": {"ok": True, "data": data}}]}}


def same_city_state(**over):
    st = state_for("15:00", "17:00", {"budget_krw": 200000})
    st["origin"] = {"query": "대구 중구", "lat": HOME["lat"], "lng": HOME["lng"]}
    st["interview"] = {**st["interview"], "lat": VENUE["lat"], "lng": VENUE["lng"], "start_at": "2026-11-25T15:00:00+09:00",
                       "end_at": "2026-11-25T17:00:00+09:00"}
    st["tool_results"] = routes_result()
    return {**st, **over}


def test_first_judge_asks_replan_to_fetch_city_routes():
    upd = judge(same_city_state(), ctx())
    assert upd["route_options"] == [] and upd["satisfied"] is False and upd["replan_requested"] is True
    assert "시내 경로를 조회해야" in upd["excluded"][0]["reason"] and upd["judge_basis"]["same_city"] is True


def test_replan_adds_only_city_tasks_without_llm():
    st = same_city_state(replan_requested=True)
    assert routes_same_city(st)
    out = template_plan(st, [type("T", (), {"role": "routes"})()])
    assert [(t.task_id, t.role, t.tool) for t in out.tasks] == [("t_city_out", "city_out", "search_city_route"),
                                                              ("t_city_back", "city_back", "search_city_route")]
    v = validate_tasks(out, st, REG, [], replan=True)
    assert [t.role for t in v.tasks] == ["city_out", "city_back"] and not v.rejected and not v.missing
    out_args, back_args = v.tasks[0].args, v.tasks[1].args
    assert out_args["from"] == {"lat": HOME["lat"], "lng": HOME["lng"]} and out_args["to"] == {"lat": VENUE["lat"], "lng": VENUE["lng"]}
    assert back_args["from"] == out_args["to"] and back_args["to"] == out_args["from"]


def test_replan_after_city_tasks_ran_adds_nothing():
    st = same_city_state(replan_requested=True, tool_results={**routes_result(), **city_result("t_city_out", "city_out", OUT)})
    out = template_plan(st, [type("T", (), {"role": "routes"})(), type("T", (), {"role": "city_out"})()])
    assert out.tasks == [] and out.strategy == "새로 시도할 방법 없음"


def test_one_way_replan_skips_city_back():
    st = same_city_state(replan_requested=True, constraints={"trip_type": "ONE_WAY"})
    out = template_plan(st, [type("T", (), {"role": "routes"})()])
    assert [t.role for t in out.tasks] == ["city_out"]
    v = validate_tasks(template_plan(same_city_state(replan_requested=True), [type("T", (), {"role": "routes"})()]),
                       {**st}, REG, [], replan=True)
    assert [t.role for t in v.tasks] == ["city_out"] and [r.reason for r in v.rejected] == ["편도로 계산하므로 귀가 작업은 버림"]


def test_judge_builds_city_option_after_city_routes_are_fetched():
    results = {**routes_result(), **city_result("t_city_out", "city_out", OUT), **city_result("t_city_back", "city_back", BACK)}
    upd = judge(same_city_state(tool_results=results), ctx())
    assert upd["satisfied"] is True and upd["replan_requested"] is False and upd["excluded"] == []
    (o,) = upd["route_options"]
    assert o["mode"] == "CITY" and hm(o["outbound"]["home_depart_at"]) == "13:10" and hm(o["return"]["home_arrive_at"]) == "18:00"
    assert upd["judge_basis"]["same_city"] is True and upd["judge_basis"]["arrival_buffer_min"] == 45


def test_judge_does_not_loop_when_city_route_failed():
    failed = {"t_city_out": {"tool": "search_city_route", "role": "city_out", "for_each": None, "status": "done", "reason": None,
                             "items": [{"index": None, "item_label": None, "args": {},
                                        "result": {"ok": False, "error": {"code": "NO_RESULT", "message": "경로 없음"}}}]}}
    upd = judge(same_city_state(tool_results={**routes_result(), **failed}), ctx())
    assert upd["satisfied"] is False and upd["replan_requested"] is False and upd["route_options"] == []
    assert "시내 경로를 확인하지 못했습니다" in upd["excluded"][0]["reason"] and "NO_RESULT" in upd["excluded"][0]["reason"]


def test_intercity_flow_is_unchanged_when_not_same_city():
    assert not routes_same_city({"tool_results": routes_result(same_city=False)})
    assert not routes_same_city({"tool_results": {}})


def test_response_for_city_option_carries_the_rule():
    results = {**routes_result(), **city_result("t_city_out", "city_out", OUT), **city_result("t_city_back", "city_back", BACK)}
    st = same_city_state(tool_results=results, user_input="x")
    st.update(judge(st, ctx()))
    r = build_response(st, date(2026, 11, 20))
    assert r["kind"] == "plan" and "같은 도시" in r["basis"]["city_rule"] and r["recommended"]["links"][0]["provider"] == "KAKAOMAP"


# ---- 계획 저장 ----

def test_city_option_can_be_saved_as_a_plan(tmp_path):
    db = init_db(tmp_path / "t.db")
    iid = iv_repo.create_interview("s_1", {"company": "가나전자", "start_at": "2026-11-25T15:00:00+09:00",
                                           "end_at": "2026-11-25T17:00:00+09:00", "address": "대구 동구"}, db_path=db)
    pid = plan_repo.create_plan_from_option(iid, option(), db)
    p = plan_repo.get_plan(pid, db)
    assert p.kind == "SAME_DAY" and p.round_trip_cost_krw == 3050 and p.over_budget is False
    assert [l["mode"] for l in p.outbound_legs] == ["CITY"] and p.outbound_legs[0]["from"] == "집" and p.outbound_legs[0]["duration_min"] == 55
    assert p.outbound_depart_at.isoformat() == "2026-11-25T13:10:00+09:00" and p.return_arrive_at.isoformat() == "2026-11-25T18:00:00+09:00"
    one = plan_repo.get_plan(plan_repo.create_plan_from_option(iid, option(one_way=True), db), db)
    assert one.return_legs is None and one.return_arrive_at is None and one.round_trip_cost_krw == 1500


def test_city_option_saves_through_the_plans_api():
    """계획 저장 버튼(POST /api/plans) → 시내 구간 하나씩 저장, 예매 상태 변경까지."""
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.agents.test_agent_e2e import agent_for

    agent, _ = agent_for({})
    opt = option()
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        iid = iv_repo.create_interview("s_city", {"company": "가나전자", "start_at": "2026-11-25T15:00:00+09:00",
                                                  "end_at": "2026-11-25T17:00:00+09:00", "address": "대구 수성구"},
                                       db_path=agent.settings.db_path)
        agent.graph.update_state({"configurable": {"thread_id": "s_city"}}, {"route_options": [opt], "interview": {"id": iid}})
        r = c.post("/api/plans", json={"session_id": "s_city", "interview_id": iid, "route_option_id": opt["option_id"]})
        assert r.status_code == 201, r.text
        plan = r.json()["plan"]
        assert plan["kind"] == "SAME_DAY" and plan["round_trip_cost_krw"] == 3050 and plan["over_budget"] is False
        assert [leg["mode"] for leg in plan["outbound_legs"]] == ["CITY"] and [leg["mode"] for leg in plan["return_legs"]] == ["CITY"]
        assert plan["outbound_depart_at"].startswith("2026-11-25T13:10") and plan["return_arrive_at"].startswith("2026-11-25T18:00")
        booked = c.patch(f"/api/plans/{plan['id']}", json={"outbound_status": "BOOKED"})
        assert booked.status_code == 200 and booked.json()["plan"]["outbound_status"] == "BOOKED"


# ---- 기존 일정과 충돌 알림 (2026-11-20) ----

def ev(title: str, a: str, b: str, **extra):
    return {"title": title, "start_at": f"2026-11-25T{a}:00+09:00", "end_at": f"2026-11-25T{b}:00+09:00",
            "all_day": False, "created_by_agent": False, **extra}


MOVING = ev("비밀 스터디", "13:30", "14:00")       # 가는 길(13:10~14:05)에 겹침
IN_INTERVIEW = ev("비밀 면접 준비", "15:30", "16:00")  # 면접 시간에 겹침


def schedule_result(events=None, ok=True):
    res = ({"ok": True, "data": {"events": events or []}} if ok
           else {"ok": False, "error": {"code": "AUTH_EXPIRED", "message": "인증 만료"}})
    return {"t_schedule": {"tool": "list_schedule", "role": "schedule", "for_each": None, "status": "done", "reason": None,
                           "items": [{"index": None, "item_label": None, "args": {}, "result": res}]}}


def judged_response(events=None, ok=True, with_schedule=True):
    results = {**routes_result(), **city_result("t_city_out", "city_out", OUT), **city_result("t_city_back", "city_back", BACK),
               **(schedule_result(events, ok) if with_schedule else {})}
    st = same_city_state(tool_results=results, user_input="x")
    st.update(judge(st, ctx()))
    return build_response(st, date(2026, 11, 25) - (date(2026, 11, 25) - date(2026, 11, 20)))


def test_moving_overlap_asks_for_adjustment():
    from app.agents.nodes.respond import render_text
    r = judged_response([MOVING])
    assert r["conflicts"] == {"count": 1, "moving": 1, "interview": 0} and r["schedule_check"]["status"] == "OK"
    assert "조정이 필요합니다" in render_text(r)


def test_interview_time_overlap_only_asks_to_check():
    from app.agents.nodes.respond import render_text
    r = judged_response([IN_INTERVIEW])
    assert r["conflicts"] == {"count": 1, "moving": 0, "interview": 1}
    text = render_text(r)
    assert "면접 시간에 걸친 일정" in text and "조정이 필요합니다" not in text


def test_no_overlap_has_no_notice():
    from app.agents.nodes.respond import conflict_notice, render_text
    r = judged_response([ev("먼 일정", "08:00", "09:00"), ev("종일", "00:00", "23:59", all_day=True),
                         ev("내가 만든 일정", "13:30", "14:00", created_by_agent=True)])
    assert r["conflicts"]["count"] == 0 and conflict_notice(r) == [] and "⚠" not in render_text(r)


def test_calendar_failure_is_notified_but_route_still_answered():
    from app.agents.nodes.respond import render_text
    r = judged_response(ok=False)
    assert r["kind"] == "plan" and r["schedule_check"]["status"] == "FAILED"
    assert "캘린더를 확인하지 못해" in render_text(r)


def test_skipped_schedule_lookup_says_nothing():
    from app.agents.nodes.respond import conflict_notice
    r = judged_response(with_schedule=False)
    assert r["schedule_check"]["status"] == "SKIPPED" and conflict_notice(r) == []


def test_llm_never_sees_event_titles():
    import json

    from app.agents.nodes.respond import llm_view
    r = judged_response([MOVING, IN_INTERVIEW])
    sent = json.dumps(llm_view(r), ensure_ascii=False)
    assert "비밀" not in sent and "13:30" not in sent
    assert "조정이 필요합니다" in sent                           # 알림 문장은 전달 (개수·구간만)
    assert r["recommended"]["overlapping_events"][0]["title"] == "비밀 스터디"   # 화면 카드에는 제목이 있다


def test_notice_is_appended_when_llm_omits_it():
    from tests.agents.test_respond import run
    results = {**routes_result(), **city_result("t_city_out", "city_out", OUT), **city_result("t_city_back", "city_back", BACK),
               **schedule_result([MOVING])}
    st = same_city_state(tool_results=results, user_input="x")
    st.update(judge(st, ctx()))
    upd, log, _ = run(st, "집에서 13:10에 출발하면 됩니다.")
    assert upd["answer"].startswith("집에서 13:10에 출발하면 됩니다.") and "조정이 필요합니다" in upd["answer"]
    assert "비밀" not in str(log)                    # 모델에 보낸 메시지에도 일정 제목 없음


def test_plans_api_reports_schedule_conflicts_on_save_and_detail():
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.tools.schedule import LocalScheduleStore
    from tests.agents.test_agent_e2e import agent_for

    agent, _ = agent_for({})
    opt = option()
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        store = LocalScheduleStore(agent.settings)
        store.add_user_event("비밀 스터디", "2026-11-25T13:30:00+09:00", "2026-11-25T14:00:00+09:00")
        store.add_user_event("먼 일정", "2026-11-25T08:00:00+09:00", "2026-11-25T09:00:00+09:00")
        iid = iv_repo.create_interview("s_conf", {"company": "가나전자", "start_at": "2026-11-25T15:00:00+09:00",
                                                  "end_at": "2026-11-25T17:00:00+09:00", "address": "대구 수성구"},
                                       db_path=agent.settings.db_path)
        agent.graph.update_state({"configurable": {"thread_id": "s_conf"}}, {"route_options": [opt], "interview": {"id": iid}})
        r = c.post("/api/plans", json={"session_id": "s_conf", "interview_id": iid, "route_option_id": opt["option_id"]})
        assert r.status_code == 201, r.text
        conflicts = r.json()["schedule_conflicts"]
        assert [(x["phase"], x["while_moving"]) for x in conflicts] == [("OUTBOUND", True)]
        detail = c.get(f"/api/plans/{r.json()['plan']['id']}").json()
        assert detail["schedule_conflicts"] == conflicts
        assert c.get("/api/plans").status_code == 200       # 목록은 캘린더를 부르지 않는다


def test_plans_api_still_works_when_calendar_fails(monkeypatch):
    from fastapi.testclient import TestClient

    import app.api.plans as plans_api
    from app.main import create_app
    from tests.agents.test_agent_e2e import agent_for

    def boom(*a, **k):
        raise RuntimeError("calendar down")

    monkeypatch.setattr(plans_api, "get_store", boom)
    agent, _ = agent_for({})
    opt = option()
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        iid = iv_repo.create_interview("s_fail", {"company": "가나전자", "start_at": "2026-11-25T15:00:00+09:00",
                                                  "end_at": "2026-11-25T17:00:00+09:00", "address": "대구 수성구"},
                                       db_path=agent.settings.db_path)
        agent.graph.update_state({"configurable": {"thread_id": "s_fail"}}, {"route_options": [opt], "interview": {"id": iid}})
        r = c.post("/api/plans", json={"session_id": "s_fail", "interview_id": iid, "route_option_id": opt["option_id"]})
        assert r.status_code == 201 and r.json()["schedule_conflicts"] == []


def test_delete_chat_clears_context_and_logs_but_keeps_saved_plans():
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.agents.test_agent_e2e import agent_for

    agent, _ = agent_for({})
    opt = option()
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        iid = iv_repo.create_interview("s_del", {"company": "가나전자", "start_at": "2026-11-25T15:00:00+09:00",
                                                 "end_at": "2026-11-25T17:00:00+09:00", "address": "대구 수성구"},
                                       db_path=agent.settings.db_path)
        cfg = {"configurable": {"thread_id": "s_del"}}
        agent.graph.update_state(cfg, {"route_options": [opt], "interview": {"id": iid}})
        pid = c.post("/api/plans", json={"session_id": "s_del", "interview_id": iid, "route_option_id": opt["option_id"]}).json()["plan"]["id"]
        assert agent.graph.get_state(cfg).values
        assert c.delete("/api/chat/s_del").status_code == 204
        assert not agent.graph.get_state(cfg).values                       # 대화 맥락 삭제
        assert c.get(f"/api/plans/{pid}").status_code == 200               # 저장한 계획은 그대로
        assert c.delete("/api/chat/s_never_existed").status_code == 204    # 기록이 없어도 (브라우저에만 있는 대화)
