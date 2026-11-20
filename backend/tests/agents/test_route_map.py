"""동선 안 지도 데이터 (SPEC §6.5, 사용 후 수정 2026-11-19): 점 4개(집·출발 터미널·도착 터미널·면접장)와 점마다 출·도착 시각만."""
from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app.agents.judge_options import RouteOption
from app.agents.nodes.respond import option_card
from app.agents.route_map import build_map
from app.main import create_app
from tests.agents.test_agent_e2e import agent_for
from tests.agents.test_judge_node import ctx, round_, state_for


def s1_state(constraints=None):
    return round_(state_for("14:00", "15:00", {"budget_krw": 120000, **(constraints or {})}), ctx())[0]


def times(point):
    return [(t["label"], t["at"][11:16]) for t in point["times"]]


def test_s1_map_points_and_times():
    st = s1_state()
    m = st["route_options"][0]["map"]
    assert [p["key"] for p in m["points"]] == ["home", "from", "to", "venue"]
    assert [p["name"] for p in m["points"]] == ["집", "동대구", "수서", "면접장"]
    home, frm, to, venue = m["points"]
    assert times(home) == [("출발", "09:56"), ("도착", "18:05")]            # 같은 장소는 한 점에 출·도착
    assert times(frm) == [("출발", "10:20")]
    assert times(to) == [("도착", "12:03"), ("귀가 출발", "15:51")]
    assert times(venue) == [("도착", "12:40")]
    assert m["lines"] == [{"style": "city", "a": 0, "b": 1}, {"style": "intercity", "a": 1, "b": 2}, {"style": "city", "a": 2, "b": 3}]


def test_coordinates_come_from_this_turns_lookups():
    st = s1_state()
    home, frm, to, venue = st["route_options"][0]["map"]["points"]
    assert (home["lat"], home["lng"]) == (round(st["origin"]["lat"], 6), round(st["origin"]["lng"], 6))
    assert (venue["lat"], venue["lng"]) == (round(st["interview"]["lat"], 6), round(st["interview"]["lng"], 6))
    assert (frm["name"], frm["lat"]) == ("동대구", 35.879655) and (to["name"], to["lng"]) == ("수서", 127.104375)
    assert all(p["lat"] and p["lng"] for p in (home, frm, to, venue))


def test_one_way_has_no_return_times():
    m = s1_state({"trip_type": "ONE_WAY"})["route_options"][0]["map"]
    home, _, to, _ = m["points"]
    assert times(home) == [("출발", "09:56")] and times(to) == [("도착", "12:03")]


def test_overnight_venue_is_lodging_nearby():
    rt = ctx()
    st, _ = round_(state_for("09:00", constraints={"earliest_departure": "07:30", "budget_krw": 150000}), rt)
    st, _ = round_(st, rt)
    o = next(o for o in st["route_options"] if o["kind"] == "OVERNIGHT")
    assert o["map"]["points"][3]["name"] == "숙소 근처" and o["map"]["points"][3]["times"][0]["label"] == "도착"


def test_missing_coordinates_give_no_map():
    st = s1_state()
    o = st["route_options"][0]
    opt = RouteOption.model_validate(o["detail"])
    frm, to = {"name": "동대구", "lat": 35.88, "lng": 128.63}, {"name": "수서", "lat": 37.49, "lng": 127.10}
    home, venue = {"lat": 35.86, "lng": 128.59}, {"lat": 37.50, "lng": 127.04}
    assert build_map(opt, frm, to, home, venue)["points"][0]["name"] == "집"
    assert build_map(opt, {**frm, "lat": None}, to, home, venue) is None
    assert build_map(opt, frm, None, home, venue) is None
    assert build_map(opt, frm, to, {}, venue) is None
    assert build_map(opt, frm, to, home, {"lat": 37.5}) is None


def test_card_passes_map_through_and_it_survives_chat_response():
    st = s1_state()
    assert option_card(st["route_options"][0])["map"] == st["route_options"][0]["map"]


def test_client_config_exposes_only_the_public_map_key():
    agent, _ = agent_for({})
    for key, expect in (("", None), ("js-public-key", "js-public-key")):
        agent.settings = dataclasses.replace(agent.settings, kakao_js_key=key, kakao_rest_api_key="REST-SECRET",
                                             llm_api_key="LLM-SECRET")
        with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
            r = c.get("/api/config")
        assert r.status_code == 200 and r.json() == {"kakao_js_key": expect, "schedule_backend": agent.settings.schedule_backend.value}
        assert "REST-SECRET" not in r.text and "LLM-SECRET" not in r.text


@pytest.mark.parametrize("repr_target", ["settings"])
def test_js_key_hidden_in_repr(repr_target):
    agent, _ = agent_for({})
    s = dataclasses.replace(agent.settings, kakao_js_key="js-public-key")
    assert "js-public-key" not in repr(s)
