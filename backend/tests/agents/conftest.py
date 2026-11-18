"""판단 로직 테스트 공용: 녹화한 S1~S3 응답(반월당역 → 테헤란로 212, 2026-11-24)을 재생해 판단 입력을 만든다."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.agents import judge_rules as J
from app.config import ToolMode, get_settings
from app.tools import kakao, odsay

DATE = "2026-11-24"
PREV_DATE = "2026-11-23"


@pytest.fixture(scope="session")
def s1():
    s = dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, kakao_rest_api_key="x", odsay_api_key="x")

    def place(q: str) -> dict:
        return {k: kakao.geocode_place(q, settings=s).data["places"][0][k] for k in ("lat", "lng")}

    home, venue = place("반월당역"), place("서울 강남구 테헤란로 212")
    routes = []
    for c in odsay.search_intercity_routes(home, venue, settings=s).data["candidates"]:
        f, t = c["from_terminal"], c["to_terminal"]
        fxy, txy = {"lat": f["lat"], "lng": f["lng"]}, {"lat": t["lat"], "lng": t["lng"]}

        def leg(a, b):
            return J.CityLeg.from_tool(odsay.search_city_route(a, b, settings=s).data)

        def timetable(a, b):
            return [J.Service.from_tool(x) for x in odsay.get_timetable(c["mode"], a, b, DATE, settings=s).data["services"]]

        def timetable_on(a, b, day):
            return [J.Service.from_tool(x) for x in odsay.get_timetable(c["mode"], a, b, day, settings=s).data["services"]]

        routes.append(SimpleNamespace(
            candidate=c, mode=c["mode"], from_name=f["name"], to_name=t["name"],
            access=leg(home, fxy), egress=leg(txy, venue), back_access=leg(venue, txy), back_egress=leg(fxy, home),
            outbound=timetable(f["id"], t["id"]), inbound=timetable(t["id"], f["id"]),
            # 시간표 API 는 날짜를 받지 않으므로 같은 픽스처에서 전날(월) 운행 편만 고른 결과
            outbound_prev_day=timetable_on(f["id"], t["id"], PREV_DATE),
        ))
    return SimpleNamespace(home=home, venue=venue, routes=routes, train=routes[0])


def route_data(r, with_prev_day: bool = False):
    """conftest 경로 묶음 → judge_options.RouteData."""
    from app.agents.judge_options import RouteData

    return RouteData(mode=r.mode, from_name=r.from_name, to_name=r.to_name, access=r.access, egress=r.egress,
                     back_access=r.back_access, back_egress=r.back_egress, outbound=r.outbound, inbound=r.inbound,
                     outbound_prev_day=r.outbound_prev_day if with_prev_day else None)
