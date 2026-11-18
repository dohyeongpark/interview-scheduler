"""T3 geocode_place, T5 search_lodging_area — tests/fixtures/kakao 녹화 응답 재생 (2026-11-18 녹화)."""
from __future__ import annotations

import dataclasses

import pytest

from app.config import ToolMode, get_settings
from app.schemas.tool import ErrorCode
from app.tools import kakao

GANGNAM_STATION = {"lat": 37.4979, "lng": 127.0276}


@pytest.fixture
def s():
    # 재생 모드라도 키 확인은 먼저 한다 → 테스트용 가짜 키
    return dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, kakao_rest_api_key="test-key")


# ---- T3 ----

def test_geocode_address(s):
    r = kakao.geocode_place("서울 강남구 테헤란로 212", settings=s)
    assert r.ok and r.meta.cached
    assert r.data["source"] == "address"
    place = r.data["places"][0]
    assert isinstance(place["lat"], float) and isinstance(place["lng"], float)
    assert place["lat"] == pytest.approx(37.5013, abs=1e-3)


def test_geocode_falls_back_to_keyword(s):
    r = kakao.geocode_place("멀티캠퍼스 역삼", settings=s)
    assert r.ok
    assert r.data["source"] == "keyword"
    assert r.data["places"][0]["address"] == "서울 강남구 테헤란로 212"


def test_geocode_exact_name_wins(s):
    r = kakao.geocode_place("동대구역", settings=s)
    assert r.ok
    assert r.data["places"][0]["name"] == "동대구역"


def test_geocode_ambiguous_returns_candidates(s):
    r = kakao.geocode_place("스타벅스", settings=s)
    assert r.error.code is ErrorCode.AMBIGUOUS
    cands = r.error.details["candidates"]
    assert 2 <= len(cands) <= kakao.AMBIGUOUS_CANDIDATES
    assert all({"name", "address", "lat", "lng"} <= c.keys() for c in cands)


def test_geocode_no_result(s):
    r = kakao.geocode_place("zzqx면접장없는장소8841", settings=s)
    assert r.error.code is ErrorCode.NO_RESULT


def test_geocode_empty_query_is_invalid(s):
    assert kakao.geocode_place("", settings=s).error.code is ErrorCode.INVALID_INPUT


def test_missing_key(s):
    r = kakao.geocode_place("강남역", settings=dataclasses.replace(s, kakao_rest_api_key=""))
    assert r.error.code is ErrorCode.MISSING_API_KEY  # S4


# ---- T5 ----

def test_lodging_area(s):
    r = kakao.search_lodging_area(GANGNAM_STATION, 1000, settings=s)
    assert r.ok
    assert r.data["count"] >= len(r.data["samples"]) > 0
    assert len(r.data["samples"]) <= kakao.LODGING_SAMPLES
    sample = r.data["samples"][0]
    assert set(sample) == {"name", "address", "place_url", "distance_m"}  # 가격 없음
    distances = [x["distance_m"] for x in r.data["samples"]]
    assert distances == sorted(distances)


def test_lodging_no_result(s):
    r = kakao.search_lodging_area({"lat": 34.0, "lng": 124.5}, 100, settings=s)
    assert r.error.code is ErrorCode.NO_RESULT


@pytest.mark.parametrize("radius", [0, kakao.MAX_RADIUS_M + 1])
def test_lodging_radius_limit(s, radius):
    r = kakao.search_lodging_area(GANGNAM_STATION, radius, settings=s)
    assert r.error.code is ErrorCode.INVALID_INPUT  # 호출 전에 막음


def test_lodging_bad_center(s):
    r = kakao.search_lodging_area({"lat": 137.0, "lng": 127.0}, settings=s)
    assert r.error.code is ErrorCode.INVALID_INPUT


# ---- 순수 함수 ----

def p(name: str, lat: float, lng: float) -> dict:
    return {"name": name, "address": "", "lat": lat, "lng": lng, "place_url": None}


def test_pick_place_rules():
    a, near, far = p("A", 37.5, 127.0), p("B", 37.501, 127.0), p("C", 35.0, 128.0)
    assert kakao.pick_place("x", [a]) is a
    assert kakao.pick_place("C", [a, far]) is far          # 이름 정확히 일치
    assert kakao.pick_place("x", [a, near]) is a           # 500m 안 → 같은 곳
    assert kakao.pick_place("x", [a, far]) is None         # 구분 불가


@pytest.mark.parametrize(("status", "body", "code"), [
    (401, {"errorType": "AccessDeniedError", "message": "wrong appKey"}, ErrorCode.AUTH_FAILED),
    (403, {"message": "App(x) disabled OPEN_MAP_AND_LOCAL service."}, ErrorCode.AUTH_FAILED),
    (400, {"message": "radius"}, ErrorCode.INVALID_INPUT),
    (429, {}, ErrorCode.RATE_LIMITED),
    (503, "unavailable", ErrorCode.UPSTREAM_ERROR),
])
def test_parse_error(status, body, code):
    assert kakao.parse_error(status, body).code is code


def test_parse_error_ok():
    assert kakao.parse_error(200, {"documents": []}) is None


def test_disabled_service_hint():
    err = kakao.parse_error(403, {"message": "App disabled OPEN_MAP_AND_LOCAL service."})
    assert "카카오맵 사용 설정" in err.message


def test_station_with_nearby_places_is_one_place(s):
    # '반월당역': 1·2호선 출구와 주변 아파트·의원이 최대 304m 안 → 같은 곳 (2026-11-18 녹화)
    r = kakao.geocode_place("반월당역", settings=s)
    assert r.ok
    assert r.data["places"][0]["name"] == "반월당역 대구1호선"
