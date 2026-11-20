"""같은 도시 안 이동 안 (SPEC §5.3 시내 이동) [사용 후 수정 2026-11-20]. 순수 함수 — 시내 경로 조회(T4) 결과로 안 하나를 만든다.

시내 대중교통은 편명·시간표가 없어 '소요 시간'으로만 계산한다.
  집 출발 = 도착 기준(면접 시작 − 도착 여유) − 시내 소요 − CITY_SAFETY_MIN   (소요는 평균값이라 안전 여유를 더 둠 [가정])
  귀가    = 면접 종료 직후 출발, 집 도착 = 종료 + 귀가 소요 (귀가 경로를 못 구하면 가는 편 소요로 추정)
  비용    = 가는 편 요금 + 귀가 요금 (편도면 가는 편만), 예산 판정은 도시 간 안과 같은 규칙(budget_verdict)
도시 간 안과 같은 모양(route_options 항목)으로 돌려줘 카드·지도·계획 저장이 그대로 쓴다. 편명이 없어 detail 에 시내 구간(city)을 담는다.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.agents.judge_options import budget_verdict
from app.agents.judge_overlap import _window, find_overlapping_events
from app.agents.judge_rules import CostItem, RoundTripCost
from app.agents.timeutil import iso, minutes, to_kst

CITY_SAFETY_MIN = 10     # 평균 소요에 더하는 안전 여유 [가정]
SERVICE = "시내 대중교통"
WALK_SERVICE = "도보"


def _ok(p: dict[str, Any] | None) -> bool:
    return bool(p) and p.get("lat") is not None and p.get("lng") is not None  # type: ignore[union-attr]


def _service_name(route: dict[str, Any]) -> str:
    legs = route.get("legs") or []
    return WALK_SERVICE if legs and all(leg.get("mode") == "WALK" for leg in legs) else SERVICE


def build_city_option(*, start: datetime, end: datetime | None, arrival_min: int, earliest: datetime | None,
                      max_transfers: int | None, budget_krw: int | None, one_way: bool, out: dict[str, Any],
                      back: dict[str, Any] | None, home: dict[str, Any], venue: dict[str, Any],
                      events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """out·back = search_city_route 결과 data {duration_min, transfers, fare_krw, legs[]}, home·venue = {lat, lng}."""
    dur = int(out["duration_min"])
    deadline = to_kst(start) - minutes(arrival_min)
    arrive = deadline - minutes(CITY_SAFETY_MIN)
    depart = arrive - minutes(dur)
    service = _service_name(out)
    notes = [f"같은 도시 안 이동이라 {service} 평균 소요 {dur}분으로 계산했습니다 (시간표 없음, 실제 배차는 길찾기 앱에서 확인)"]
    if out.get("transfers"):
        notes.append(f"환승 {out['transfers']}회")
    if earliest is not None and depart < to_kst(earliest):
        notes.append(f"희망 출발 시각 {to_kst(earliest):%H:%M}보다 {int((to_kst(earliest) - depart).total_seconds() // 60)}분 일찍 출발해야 합니다")
    if max_transfers is not None and (out.get("transfers") or 0) > max_transfers:
        notes.append(f"환승 {out['transfers']}회가 상한 {max_transfers}회를 넘습니다")

    back_dur = int((back or out)["duration_min"])
    fare_out = out.get("fare_krw")
    fare_back = (back or out).get("fare_krw")
    if one_way:
        status, home_arrive, ret_depart = "NOT_NEEDED", None, None
    elif end is None:
        status, home_arrive, ret_depart = "END_UNKNOWN", None, None
        notes.append("면접 종료 시각을 몰라 귀가 시각은 정하지 않았습니다 (요금은 가는 편과 같게 반영)")
    else:
        status = "SELECTED"
        ret_depart = to_kst(end)
        home_arrive = ret_depart + minutes(back_dur)

    items = [CostItem(label=f"가는 편 {service}", fare_krw=fare_out)]
    if not one_way:
        items.append(CostItem(label=f"귀가편 {service}", fare_krw=fare_back))
    pending = [f"{i.label} 요금을 확인하지 못했습니다" for i in items if i.fare_krw is None]
    known = None if any(i.fare_krw is None for i in items) else sum(i.fare_krw for i in items)  # type: ignore[misc]
    cost = RoundTripCost(items=items, outbound_krw=fare_out, return_krw=None if one_way else fare_back,
                         round_trip_krw=known, pending=pending)
    verdict = budget_verdict(cost, budget_krw, False, one_way)

    ret_view = {"available": True, "status": status, "service": SERVICE if status == "SELECTED" else None,
                "home_arrive_at": iso(home_arrive) if home_arrive else None, "fare_krw": fare_back if not one_way else None,
                "fare_basis": "시내 대중교통 요금", "reasons": []}
    points = None
    if _ok(home) and _ok(venue):
        home_times = [{"label": "출발", "at": iso(depart)}] + ([{"label": "도착", "at": iso(home_arrive)}] if home_arrive else [])
        points = {"points": [
            {"key": "home", "name": "집", "lat": round(float(home["lat"]), 6), "lng": round(float(home["lng"]), 6), "times": home_times},
            {"key": "venue", "name": "면접장", "lat": round(float(venue["lat"]), 6), "lng": round(float(venue["lng"]), 6),
             "times": [{"label": "도착", "at": iso(arrive)}]}],
            "lines": [{"style": "city", "a": 0, "b": 1}]}

    legs_out = [{"mode": "CITY", "name": service, "from": "집", "to": "면접장", "duration_min": dur,
                 "depart_at": iso(depart), "arrive_at": iso(arrive), "fare_krw": fare_out}]
    legs_back = None if status != "SELECTED" else [{"mode": "CITY", "name": SERVICE, "from": "면접장", "to": "집", "duration_min": back_dur,
                                                    "depart_at": iso(ret_depart), "arrive_at": iso(home_arrive), "fare_krw": fare_back}]
    detail = {
        "outbound": {"home_depart_at": iso(depart), "venue_arrive_at": iso(arrive),
                     "service": {"service_type": service, "depart_at": iso(depart), "arrive_at": iso(arrive), "fare_krw": fare_out}},
        "return_choice": {"recommended": None if status != "SELECTED" else {
            "service": {"service_type": SERVICE, "depart_at": iso(ret_depart), "arrive_at": iso(home_arrive), "fare_krw": fare_back},
            "home_arrive_at": iso(home_arrive)}},
        "cost": {"outbound_krw": fare_out, "return_krw": None if one_way else fare_back, "round_trip_krw": known},
        "budget": verdict.model_dump(mode="json"), "lodging_area": None,
        "city": {"outbound_legs": legs_out, "return_legs": legs_back},
    }
    return {
        "option_id": "SAME_DAY:CITY:집->면접장", "kind": "SAME_DAY", "variant": None, "route": "CITY 집→면접장", "mode": "CITY",
        "from_name": "집", "to_name": "면접장",
        "outbound": {"service": service, "home_depart_at": iso(depart), "venue_arrive_at": iso(arrive), "deadline": iso(deadline),
                     "slack_min": CITY_SAFETY_MIN, "fare_krw": fare_out, "ok": True},
        "outbound_alternatives": [], "return": ret_view,
        "cost": {"round_trip_krw": known, "outbound_krw": fare_out, "return_krw": None if one_way else fare_back, "pending": pending},
        "budget": verdict.model_dump(mode="json"), "lodging_depart_by": None, "notes": notes,
        "overlapping_events": [c.view() for c in find_overlapping_events(_window(depart, start, end, home_arrive), events or [])],
        "timeline_outbound": [], "timeline_return": [], "map": points, "detail": detail,
    }
