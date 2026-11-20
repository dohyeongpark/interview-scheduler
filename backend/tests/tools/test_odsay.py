"""T1·T2·T4 — tests/fixtures/odsay 재생.

정상 경로 응답은 API 점검(2026-11-18) 원본, 경계 사례는 scripts/record_fixtures.py odsay_edge 로 녹화.
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime

import pytest

from app.config import ToolMode, get_settings
from app.schemas.tool import ErrorCode
from app.tools import odsay
from app.tools.base import ApiError

BANWOLDANG = {"lat": 35.8655, "lng": 128.5936}
GANGNAM = {"lat": 37.4979, "lng": 127.0276}
SEOUL_STN = {"lat": 37.5547, "lng": 126.9707}
NEAR_GANGNAM = {"lat": 37.4985, "lng": 127.0280}
SEA = {"lat": 34.0, "lng": 124.5}
DONGDAEGU, SUSEO = 3300074, 3300333
SEODAEGU_EXP, SEOUL_EXP = 3400053, 4000057


@pytest.fixture
def s():
    return dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, odsay_api_key="test-key")


# ---- T1 ----

def test_intercity_candidates_top2_per_mode(s):
    r = odsay.search_intercity_routes(BANWOLDANG, GANGNAM, settings=s)
    assert r.ok and not r.data["same_city"]
    cands = r.data["candidates"]
    by_mode: dict[str, list] = {}
    for c in cands:
        by_mode.setdefault(c["mode"], []).append(c)
    assert set(by_mode) == {"TRAIN", "EXPRESS_BUS"}  # 시외버스는 출발 터미널이 멀어 제외 (아래 테스트)
    assert all(len(v) <= odsay.TOP_PER_MODE for v in by_mode.values())
    for v in by_mode.values():
        assert [c["rank_minutes"] for c in v] == sorted(c["rank_minutes"] for c in v)

    first = by_mode["TRAIN"][0]
    assert (first["from_terminal"]["id"], first["to_terminal"]["id"]) == (DONGDAEGU, SUSEO)
    assert first["duration_min"] == 91 and first["base_fare_krw"] == 37500
    assert first["from_terminal"]["lat"] == pytest.approx(35.8797, abs=1e-3)
    assert first["rank_minutes"] == 91 + first["access_estimate_min"] + first["egress_estimate_min"]

    # 서울고속터미널(강남역에서 약 2km)이 동서울(약 7km)보다 앞
    assert [c["to_terminal"]["name"] for c in by_mode["EXPRESS_BUS"]] == ["서울고속버스터미널"] * 2


def _path(traffic: int, sid: int, eid: int, minutes: int, s_xy: tuple, e_xy: tuple) -> dict:
    return {"pathType": 11 if traffic == 4 else 12, "subPath": [{
        "trafficType": traffic, "trainType": 1, "sectionTime": minutes, "payment": 10000,
        "startID": sid, "startName": f"S{sid}", "startY": s_xy[0], "startX": s_xy[1],
        "endID": eid, "endName": f"E{eid}", "endY": e_xy[0], "endX": e_xy[1],
    }]}


def test_rank_uses_access_and_egress_distance():
    origin, dest = odsay.LatLng(lat=35.87, lng=128.60), odsay.LatLng(lat=37.50, lng=127.03)
    far_fast = _path(4, 1, 9, 90, (35.735, 128.60), (37.50, 127.03))  # 출발역이 약 15km (제외 기준 안)
    near_slow = _path(4, 2, 9, 110, (35.87, 128.61), (37.50, 127.03))  # 출발역이 1km 안
    cands, _ = odsay.build_candidates({"path": [far_fast, near_slow]}, origin, dest)
    assert [c["from_terminal"]["id"] for c in cands] == [2, 1]
    assert cands[1]["access_estimate_min"] >= 40
    assert cands[0]["egress_estimate_min"] == 0
    assert "access_km" not in cands[0]  # 내부 계산값은 출력하지 않음


def test_far_origin_absolute_limit():
    origin, dest = odsay.LatLng(lat=35.87, lng=128.60), odsay.LatLng(lat=37.50, lng=127.03)
    near = _path(4, 1, 9, 110, (35.87, 128.61), (37.50, 127.03))
    far = _path(6, 2, 9, 90, (35.60, 128.60), (37.50, 127.03))  # 약 30km > 20km
    cands, excluded = odsay.build_candidates({"path": [near, far]}, origin, dest)
    assert [c["from_terminal"]["id"] for c in cands] == [1]
    assert excluded[0]["kind"] == "INTERCITY_BUS" and "30km" in excluded[0]["reason"]


def test_far_origin_relative_limit_for_rural_origin():
    # 가장 가까운 역도 25km 떨어진 지역 → 기준 50km. 40km 역은 남기고 60km 역은 제외
    origin, dest = odsay.LatLng(lat=36.00, lng=128.00), odsay.LatLng(lat=37.50, lng=127.03)
    p25 = _path(4, 1, 9, 100, (36.225, 128.00), (37.50, 127.03))
    p40 = _path(4, 2, 9, 100, (36.36, 128.00), (37.50, 127.03))
    p60 = _path(4, 3, 9, 100, (36.54, 128.00), (37.50, 127.03))
    cands, excluded = odsay.build_candidates({"path": [p25, p40, p60]}, origin, dest)
    assert [c["from_terminal"]["id"] for c in cands] == [1, 2]
    assert len(excluded) == 1 and "S3" in excluded[0]["reason"]


def test_rank_without_coordinates_falls_back_to_duration():
    a = _path(4, 1, 9, 120, (35.6, 128.6), (37.5, 127.0))
    b = _path(4, 2, 9, 100, (35.9, 128.6), (37.5, 127.0))
    cands, _ = odsay.build_candidates({"path": [a, b]})
    assert [c["from_terminal"]["id"] for c in cands] == [2, 1]
    assert cands[0]["access_estimate_min"] is None


def test_intercity_dedupes_terminal_pairs(s):
    cands = odsay.search_intercity_routes(BANWOLDANG, GANGNAM, settings=s).data["candidates"]
    keys = [(c["mode"], c["from_terminal"]["id"], c["to_terminal"]["id"]) for c in cands]
    assert len(keys) == len(set(keys))


def test_intercity_excludes_air(s):
    r = odsay.search_intercity_routes(BANWOLDANG, GANGNAM, settings=s)
    assert {"kind": "AIR", "reason": "항공 경로는 MVP 범위 밖"} in r.data["excluded"]
    assert all(c["mode"] != "AIR" for c in r.data["candidates"])


def test_intercity_excludes_far_origin_terminals(s):
    r = odsay.search_intercity_routes(BANWOLDANG, GANGNAM, settings=s)
    far = [e for e in r.data["excluded"] if e["kind"] == "INTERCITY_BUS"]
    assert len(far) == 3
    assert any("현풍시외버스터미널" in e["reason"] for e in far)
    assert any("군위시외버스공용터미널" in e["reason"] for e in far)


def test_intercity_no_result(s):
    r = odsay.search_intercity_routes(SEA, GANGNAM, settings=s)
    assert r.error.code is ErrorCode.NO_RESULT


def test_same_city_and_no_candidates():
    assert odsay.build_candidates({"path": []}) == ([], [])
    mixed = {"path": [{"pathType": 20, "subPath": [{"trafficType": 6}, {"trafficType": 5}]}]}
    assert odsay.build_candidates(mixed)[1][0]["kind"] == "MIXED"


def test_missing_key(s):
    r = odsay.search_intercity_routes(BANWOLDANG, GANGNAM, settings=dataclasses.replace(s, odsay_api_key=""))
    assert r.error.code is ErrorCode.MISSING_API_KEY


# ---- T2 ----

def test_train_timetable_weekday(s):
    r = odsay.get_timetable("TRAIN", DONGDAEGU, SUSEO, "2026-11-24", settings=s)  # 화요일
    assert r.ok
    svc = r.data["services"]
    assert len(svc) == 42  # '매일' 35 + '월화수목' 7
    assert "평일 요금" in r.meta.basis and "2026-11-24(화)" in r.meta.basis
    first = svc[0]
    assert first["depart_at"] == "2026-11-24T05:48:00+09:00"
    assert first["arrive_at"] == "2026-11-24T07:35:00+09:00"
    assert first["fare_krw"] == 37500
    assert [x["depart_at"] for x in svc] == sorted(x["depart_at"] for x in svc)


def test_train_timetable_filters_run_day(s):
    fri = odsay.get_timetable("TRAIN", DONGDAEGU, SUSEO, "2026-11-27", settings=s)
    sat = odsay.get_timetable("TRAIN", DONGDAEGU, SUSEO, "2026-11-28", settings=s)
    assert len(fri.data["services"]) == 35
    assert all(x["run_day"] == "매일" for x in fri.data["services"])
    assert "주말 요금" in sat.meta.basis


def test_train_return_direction(s):
    r = odsay.get_timetable("TRAIN", SUSEO, DONGDAEGU, "2026-11-24", settings=s)
    assert r.ok
    assert r.data["from_terminal"]["name"] == "수서"


def test_bus_timetable_arrival_and_after_midnight(s):
    r = odsay.get_timetable("EXPRESS_BUS", SEODAEGU_EXP, SEOUL_EXP, date(2026, 11, 24), settings=s)
    assert r.ok
    assert "금요일 기준" in r.meta.basis
    svc = r.data["services"]
    first, last = svc[0], svc[-1]
    assert first["depart_at"] == "2026-11-24T06:00:00+09:00"
    assert first["arrive_at"] == "2026-11-24T09:10:00+09:00"  # 06:00 + 190분
    assert last["depart_at"] == "2026-11-25T01:30:00+09:00"   # '25:30'
    assert last["train_or_bus_type"] == "심야 우등"


def test_bus_timetable_fare_per_class(s):
    r = odsay.get_timetable("EXPRESS_BUS", SEODAEGU_EXP, SEOUL_EXP, "2026-11-24", settings=s)
    assert r.data["no_fare_count"] == 0
    fares = {(x["seat_class"], x["fare_krw"]) for x in r.data["services"]}
    assert ("일반", 20300) in fares and ("우등", 30000) in fares and ("프리미엄", 39000) in fares


def test_timetable_invalid_mode(s):
    r = odsay.get_timetable("AIR", 1, 2, settings=s)
    assert r.error.code is ErrorCode.INVALID_INPUT


# ---- T4 ----

def test_city_route_shortest(s):
    r = odsay.search_city_route(SEOUL_STN, GANGNAM, settings=s)
    assert r.ok
    assert r.data["duration_min"] == 33
    assert r.data["transfers"] == 1
    assert r.data["fare_krw"] == 1650
    assert [leg["name"] for leg in r.data["legs"] if leg["mode"] == "SUBWAY"] == ["수도권 4호선", "수도권 2호선"]


def test_city_route_return_called_separately(s):
    back = odsay.search_city_route(GANGNAM, SEOUL_STN, settings=s)
    assert back.ok  # 귀가 방향도 자기 픽스처가 있음 (가는 방향을 뒤집어 쓰지 않음)


def test_city_route_within_700m_walks(s):
    r = odsay.search_city_route(GANGNAM, NEAR_GANGNAM, settings=s)
    assert r.ok
    assert r.data["legs"] == [{"mode": "WALK", "name": None, "duration_min": r.data["duration_min"]}]
    assert 1 <= r.data["duration_min"] <= 5
    assert "도보" in r.meta.basis


# ---- 순수 함수 ----

@pytest.mark.parametrize(("run_day", "day", "expected"), [
    ("매일", date(2026, 11, 28), True),
    ("월화수목", date(2026, 11, 26), True),   # 목
    ("월화수목", date(2026, 11, 27), False),  # 금
    ("토일", date(2026, 11, 29), True),
    ("평일", date(2026, 11, 28), False),
    ("주말", date(2026, 11, 28), True),
    ("격주 운행", date(2026, 11, 28), None),
])
def test_runs_on(run_day, day, expected):
    assert odsay.runs_on(run_day, day) is expected


def test_at_handles_after_midnight():
    assert odsay.at(date(2026, 11, 24), "25:30") == datetime.fromisoformat("2026-11-25T01:30:00+09:00")


@pytest.mark.parametrize(("body", "code"), [
    ({"error": [{"code": "500", "message": "[ApiKeyAuthFailed] ApiKey authentication failed."}]}, ErrorCode.AUTH_FAILED),
    ({"error": [{"code": "500", "message": "internal"}]}, ErrorCode.UPSTREAM_ERROR),
    ({"error": {"code": "-9", "msg": "필수 입력값 누락"}}, ErrorCode.INVALID_INPUT),
    ({"error": {"code": "-99", "msg": "검색결과 없음"}}, ErrorCode.NO_RESULT),
    ({"error": {"code": "6", "msg": "서비스 지역 아님"}}, ErrorCode.NO_SERVICE),
    ({"error": {"code": "777", "msg": "?"}}, ErrorCode.UPSTREAM_ERROR),
])
def test_parse_error(body, code):
    assert odsay.parse_error(200, body).code is code


def test_parse_error_ok():
    assert odsay.parse_error(200, {"result": {}}) is None


# ---- 구미→대구처럼 ODsay 가 시내(searchType 0)로 답하는 긴 구간 [사용 후 수정 2026-11-20] ----

def _city_result(minutes: int, meters: int) -> dict:
    return {"searchType": 0, "path": [{"pathType": 2, "info": {"totalTime": minutes, "totalDistance": meters, "payment": 1950},
                                       "subPath": [{"trafficType": 2, "sectionTime": minutes}]}]}


def _inter_result() -> dict:
    train = {"pathType": 11, "info": {"totalTime": 27, "totalDistance": 40000}, "subPath": [{
        "trafficType": 4, "sectionTime": 27, "distance": 40000, "startID": 1, "startName": "구미", "startX": 128.33, "startY": 36.13,
        "endID": 2, "endName": "대구", "endX": 128.59, "endY": 35.87, "lane": [{"name": "무궁화호", "trainType": 4}]}]}
    return {"searchType": 1, "path": [train]}


def _fake_call(monkeypatch, responses: dict):
    calls = []

    def fake(endpoint, params, settings):
        calls.append(dict(params))
        key = params.get("SearchType", "default")
        if isinstance(responses[key], Exception):
            raise responses[key]
        return responses[key], False
    monkeypatch.setattr(odsay, "_call", fake)
    return calls


GUMI = {"lat": 36.1081, "lng": 128.414}
DAEGU_DONGGU = {"lat": 35.8797, "lng": 128.6285}


def test_long_city_route_is_rechecked_as_intercity(s, monkeypatch):
    """시내 145분·48km 면 SearchType=1 로 도시 간을 다시 묻고, 후보가 있으면 도시 간으로 본다."""
    calls = _fake_call(monkeypatch, {"default": _city_result(145, 47745), 1: _inter_result()})
    r = odsay.search_intercity_routes(GUMI, DAEGU_DONGGU, settings=s)
    assert r.ok and r.data["same_city"] is False and r.data["candidates"]
    assert r.data["candidates"][0]["mode"] == "TRAIN" and r.data["candidates"][0]["from_terminal"]["name"] == "구미"
    assert [c.get("SearchType") for c in calls] == [None, 1]
    assert "도시 간 경로로 다시 조회" in r.meta.basis


@pytest.mark.parametrize("minutes,meters", [(145, 20000), (60, 47745)])
def test_either_long_time_or_long_distance_triggers_recheck(s, monkeypatch, minutes, meters):
    calls = _fake_call(monkeypatch, {"default": _city_result(minutes, meters), 1: _inter_result()})
    assert odsay.search_intercity_routes(GUMI, DAEGU_DONGGU, settings=s).data["same_city"] is False
    assert len(calls) == 2


def test_short_city_route_stays_same_city_without_second_call(s, monkeypatch):
    calls = _fake_call(monkeypatch, {"default": _city_result(55, 18000)})
    r = odsay.search_intercity_routes(DAEGU_DONGGU, BANWOLDANG, settings=s)
    assert r.ok and r.data["same_city"] is True and len(calls) == 1


def test_long_city_route_without_intercity_candidates_stays_same_city(s, monkeypatch):
    for second in ({"searchType": 1, "path": []}, ApiError(ErrorCode.NO_RESULT, "없음"), {"searchType": 0, "path": []}):
        _fake_call(monkeypatch, {"default": _city_result(145, 47745), 1: second})
        r = odsay.search_intercity_routes(GUMI, DAEGU_DONGGU, settings=s)
        assert r.ok and r.data["same_city"] is True, second
