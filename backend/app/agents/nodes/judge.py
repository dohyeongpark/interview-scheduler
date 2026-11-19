"""judge 노드 (SPEC §5.1, §5.2~5.4). LLM 을 쓰지 않는다. 계산은 M2 함수(judge_options.judge)만 부른다.

1) execute 결과를 role 별로 모아 도시 간 후보마다 RouteData 를 만든다
   (for_each 원소 index = T1 후보 index. 필요한 값이 없으면 그 후보는 제외하고 사유를 남김)
2) 상태의 면접·제약·설정으로 JudgeInput 을 만든다
   - 희망 출발 "HH:MM" → 면접 날짜의 시각, 도착 여유·예산은 제약 > 사용자 설정 > 기본값
   - 선호 수단(TRAIN/BUS)이 있으면 그 수단만, 맞는 경로가 없으면 전체로 두고 메모
   - 기존 일정은 캘린더 연결 전이라 빈 목록 (PLAN §1)
   - 편도(trip_type=ONE_WAY)면 귀가편을 계산하지 않고 예산은 가는 편과 비교 [결정 2026-11-19]
3) 결과 → route_options / excluded / satisfied / relax, 불충족이면 request_replan (상한·blocking 은 그 함수가 막음)
면접장·출발지 좌표를 얻었으면 맥락(interview·origin)에 넣어 다음 턴에 다시 찾지 않게 한다.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from langgraph.runtime import Runtime

from app.agents.judge_options import JudgeInput, RouteData, judge as judge_options
from app.agents.judge_rules import Buffers, CityLeg, Constraints, Service
from app.agents.main_graph import AgentContext, AgentState, request_replan
from app.agents.mail_filter import mails_from_results, screen_mails
from app.agents.route_map import build_map
from app.agents.timeutil import at, to_kst
from app.schemas.tasks import RETURN_ROLES, is_one_way

NODE = "judge"
ROUTE_INTENTS = {"PLAN_ROUTE", "ADJUST"}
LEG_ROLES = {"access": "집 → 출발 터미널", "egress": "도착 터미널 → 면접장", "back_access": "면접장 → 귀가 터미널",
             "back_egress": "귀가 도착 터미널 → 집"}
MODE_GROUP = {"TRAIN": {"TRAIN"}, "BUS": {"EXPRESS_BUS", "INTERCITY_BUS"}}


# ---- 결과 모으기 ----

def _by_role(results: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for e in results.values():
        out.setdefault(e.get("role") or "", []).append(e)
    return out


def _single_data(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    for e in entries:
        for it in e.get("items") or []:
            r = it.get("result") or {}
            if r.get("ok") and it.get("index") is None:
                return r.get("data")
    return None


def _per_candidate(entries: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """for_each 결과 → {후보 index: result dict}. 같은 role 이 여럿이면 앞 작업 우선."""
    out: dict[int, dict[str, Any]] = {}
    for e in entries:
        for it in e.get("items") or []:
            if it.get("index") is not None and it["index"] not in out:
                out[it["index"]] = it.get("result") or {}
    return out


def _error_text(result: dict[str, Any] | None) -> str:
    err = (result or {}).get("error") or {}
    return f"{err.get('code', '결과 없음')}" + (f": {err['message']}" if err.get("message") else "")


def collect_routes(results: dict[str, Any], one_way: bool = False
                   ) -> tuple[list[RouteData], list[dict[str, Any]], dict[str, Any]]:
    """→ (RouteData 목록, 제외 사유, 참고 정보{same_city, lodging_area, venue, origin}).

    편도면 귀가 시간표·귀가 시내 구간이 없어도 후보를 제외하지 않는다.
    """
    roles = _by_role(results)
    info: dict[str, Any] = {"venue": _single_data(roles.get("venue_geocode", [])),
                            "origin": _single_data(roles.get("origin_geocode", [])),
                            "lodging_area": _single_data(roles.get("lodging_area", [])), "same_city": False,
                            "terminals": {}}   # 후보 label → {from, to} 터미널 ({name, lat, lng}) — 지도용
    excluded: list[dict[str, Any]] = []
    routes_data = _single_data(roles.get("routes", []))
    if routes_data is None:
        reason = next((e.get("reason") for e in roles.get("routes", [])), None) or "도시 간 후보를 조회하지 않음"
        return [], [{"kind": None, "route": None, "reason": f"도시 간 후보를 확인하지 못함 ({reason})"}], info
    if routes_data.get("same_city"):
        info["same_city"] = True
        return [], [{"kind": None, "route": None,
                     "reason": "출발지와 면접장이 같은 도시입니다 (시내 이동만 필요, MVP 범위 밖)"}], info
    for x in routes_data.get("excluded") or []:   # T1 단계에서 거른 후보 (항공, 너무 먼 터미널) — 재계획 사유가 아님
        excluded.append({"kind": None, "route": x.get("kind"), "reason": x.get("reason"), "stage": "candidates"})

    per = {role: _per_candidate(roles.get(role, [])) for role in
           ("outbound_timetable", "inbound_timetable", "outbound_prev_timetable", *LEG_ROLES)}
    routes: list[RouteData] = []
    for i, c in enumerate(routes_data.get("candidates") or []):
        label = f"{c.get('mode')} {(c.get('from_terminal') or {}).get('name')}→{(c.get('to_terminal') or {}).get('name')}"
        problems: list[str] = []
        info["terminals"][label] = {"from": c.get("from_terminal"), "to": c.get("to_terminal")}

        legs: dict[str, CityLeg] = {}
        for role, desc in LEG_ROLES.items():
            if one_way and role in RETURN_ROLES:
                continue
            r = per[role].get(i)
            if r and r.get("ok"):
                legs[role] = CityLeg.from_tool(r["data"])
            else:
                problems.append(f"{desc} 시내 경로를 확인하지 못함 ({_error_text(r)})")

        def services(role: str, what: str, required: bool) -> list[Service] | None:
            r = per[role].get(i)
            if r and r.get("ok"):
                return [Service.from_tool(s) for s in r["data"].get("services") or []]
            if r and (r.get("error") or {}).get("code") in ("NO_SERVICE", "NO_RESULT"):
                return []   # 운행 없음 → judge 가 "운행 편 없음"으로 처리
            if required:
                problems.append(f"{what} 시간표를 확인하지 못함 ({_error_text(r)})")
            return None

        outbound = services("outbound_timetable", "가는 편", True)
        inbound = None if one_way else services("inbound_timetable", "귀가편", True)
        prev = services("outbound_prev_timetable", "전날 가는 편", False) if i in per["outbound_prev_timetable"] else None
        if problems:
            excluded.append({"kind": None, "route": label, "reason": "; ".join(problems)})
            continue
        routes.append(RouteData(mode=c["mode"], from_name=c["from_terminal"]["name"], to_name=c["to_terminal"]["name"],
                                outbound=outbound or [], inbound=inbound or [], outbound_prev_day=prev, **legs))
    return routes, excluded, info


# ---- 입력 만들기 ----

def build_input(state: AgentState, user_settings: dict[str, Any] | None, lodging_area: dict[str, Any] | None
                ) -> JudgeInput:
    iv = state.get("interview") or {}
    cons = state.get("constraints") or {}
    us = user_settings or {}
    start = to_kst(datetime.fromisoformat(iv["start_at"]))
    end = to_kst(datetime.fromisoformat(iv["end_at"])) if iv.get("end_at") else None
    earliest = at(start.date(), cons["earliest_departure"]) if cons.get("earliest_departure") else None
    buffers = Buffers(arrival_min=cons.get("arrival_buffer_min") or us.get("arrival_buffer_min") or Buffers().arrival_min,
                      transfer_min=us.get("transfer_buffer_min") or Buffers().transfer_min)
    budget = cons["budget_krw"] if "budget_krw" in cons else us.get("budget_krw")
    return JudgeInput(interview_start=start, interview_end=end,
                      constraints=Constraints(earliest_departure=earliest, max_transfers=cons.get("max_transfers"),
                                              prefer_cheap=bool(cons.get("prefer_cheap"))),
                      buffers=buffers, budget_krw=budget, allow_overnight=cons.get("allow_overnight"),
                      one_way=is_one_way(cons),
                      lodging_area=lodging_area, schedule_events=[])


def filter_mode(routes: list[RouteData], preferred: str | None) -> tuple[list[RouteData], list[str]]:
    if not preferred or preferred not in MODE_GROUP:
        return routes, []
    keep = [r for r in routes if r.mode in MODE_GROUP[preferred]]
    if not keep:
        return routes, [f"선호 수단({'열차' if preferred == 'TRAIN' else '버스'}) 경로가 없어 모든 수단으로 비교했습니다"]
    return keep, []


# ---- 노드 ----

def judge(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    results = state.get("tool_results") or {}
    routes, excluded, info = collect_routes(results, is_one_way(state.get("constraints")))
    upd: dict[str, Any] = {}

    # 좌표를 맥락에 저장 (다음 턴·재계획에서 geocode 생략)
    for key, data in (("interview", info["venue"]), ("origin", info["origin"])):
        place = ((data or {}).get("places") or [None])[0]
        if place and (state.get(key) or {}).get("lat") is None:
            upd[key] = {**(state.get(key) or {}), "lat": place["lat"], "lng": place["lng"],
                        "resolved_name": place.get("name"), "resolved_address": place.get("address")}

    if state.get("intent") == "FETCH_MAIL" and not state.get("blocking_error"):
        # 예외: 판단 노드는 계산을 코드로만 하지만, 메일 분류는 코드 규칙을 먼저 쓰고 애매한 메일만 LLM 한 번 쓴다 (SPEC §5.2)
        mails = mails_from_results(results)
        if mails is not None:
            llm_for = runtime.context.extra.get("llm_factory")
            if llm_for is None:
                from app.agents.llm import get_llm as llm_for
            upd["mail_review"] = screen_mails(mails, llm_for, runtime.context.emitter, NODE)

    if state.get("intent") not in ROUTE_INTENTS or state.get("blocking_error"):
        upd.update(satisfied=state.get("intent") not in ROUTE_INTENTS, route_options=[], excluded=excluded, relax=[],
                   replan_requested=False)
        return upd

    loader = runtime.context.extra.get("settings_loader")
    if loader is None:
        from app.repositories.settings import get_user_settings as loader
    routes, notes = filter_mode(routes, (state.get("constraints") or {}).get("preferred_mode"))
    inp = build_input({**state, **upd}, loader(), info["lodging_area"])
    res = judge_options(routes, inp)

    excluded += [e.model_dump(mode="json") for e in res.excluded]
    names = {r.label: (r.from_name, r.to_name) for r in routes}
    cur = {**state, **upd}
    home, venue = cur.get("origin") or {}, cur.get("interview") or {}   # 집·면접장 좌표 (이번 턴 또는 이전 턴에 찾은 값)
    options = []
    for o in res.options:
        frm, to = names.get(o.route, (None, None))
        term = info["terminals"].get(o.route) or {}
        options.append({**o.view(), "mode": o.mode, "from_name": frm, "to_name": to,
                        "notes": [*notes, *o.view()["notes"]], "detail": o.model_dump(mode="json"),
                        "map": build_map(o, term.get("from"), term.get("to"), home, venue)})
    trigger = [e["reason"] for e in excluded
               if e.get("stage") != "candidates" and e.get("kind") in (None, "SAME_DAY", "OVERNIGHT")][:6]
    upd.update(route_options=options, excluded=excluded, satisfied=res.satisfied, relax=res.relax,
               judge_basis={"arrival_buffer_min": inp.buffers.arrival_min, "transfer_buffer_min": inp.buffers.transfer_min,
                            "budget_krw": inp.budget_krw, "allow_overnight": inp.allow_overnight,
                            "trip_type": "ONE_WAY" if inp.one_way else "ROUND",
                            "earliest_departure": inp.constraints.earliest_departure.isoformat()
                            if inp.constraints.earliest_departure else None,
                            "routes_compared": len(routes), "mode_note": notes})
    upd.update(request_replan({**state, **upd}, res.satisfied, trigger))
    return upd
