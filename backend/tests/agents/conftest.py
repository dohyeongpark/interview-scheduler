"""판단 로직 테스트 공용: 녹화한 S1~S3 응답(반월당역 → 테헤란로 212, 2026-11-24)을 재생해 판단 입력을 만든다."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.agents import judge_rules as J
from app.config import ToolMode, get_settings
from app.tools import kakao, odsay

DATE = "2026-11-24"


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

        routes.append(SimpleNamespace(
            candidate=c, mode=c["mode"], from_name=f["name"], to_name=t["name"],
            access=leg(home, fxy), egress=leg(txy, venue), back_access=leg(venue, txy), back_egress=leg(fxy, home),
            outbound=timetable(f["id"], t["id"]), inbound=timetable(t["id"], f["id"]),
        ))
    return SimpleNamespace(home=home, venue=venue, routes=routes, train=routes[0])
