"""카카오 로컬 API Tool — T3 geocode_place, T5 search_lodging_area (SPEC §4.3, FR-04).

API 점검 결과 (PLAN §2 G·H)
- 좌표 x=경도, y=위도가 문자열로 온다 → float 변환
- 장소명은 주소 검색으로 0건 → 키워드 검색으로 보완
- 결과 0건도 HTTP 200 + documents: []
- 한도: radius ≤ 20000m, size ≤ 15, page ≤ 45. 숙박(AD5) 결과에 가격 없음
- 잘못된 키 401, 카카오맵 사용 설정 OFF 는 403
"""
from __future__ import annotations

import math
import re
from typing import Any

from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.schemas.tool import ErrorCode, LatLng, ToolResult
from app.tools.base import ApiError, require_key, safe_tool
from app.tools.http import ApiRequest, call_api

BASE = "https://dapi.kakao.com/v2/local"
API = "kakao"

KEYWORD_SIZE = 10
SAME_PLACE_RADIUS_M = 500     # 후보가 모두 이 거리 안이면 같은 곳으로 본다 [가정]
                              # 300m 였으나 '반월당역'(1·2호선, 주변 아파트·의원 최대 304m)이 AMBIGUOUS 가 되어 늘림
AMBIGUOUS_CANDIDATES = 5
LODGING_SAMPLES = 5
MAX_RADIUS_M = 20000


# ---- 입력 모델 (레지스트리에서 Agent 에 노출) ----

class GeocodeInput(BaseModel):
    query: str = Field(min_length=1, max_length=100, description="주소 또는 장소명. 예) '서울 강남구 테헤란로 212', '멀티캠퍼스 역삼'")


class LodgingInput(BaseModel):
    center: LatLng = Field(description="면접장 또는 도착 터미널 좌표")
    radius_m: int = Field(default=1000, ge=1, le=MAX_RADIUS_M, description="검색 반경(m), 최대 20000")


# ---- 호출 ----

def parse_error(status: int, body: Any) -> ApiError | None:
    if status == 200:
        return None
    msg = body.get("message", "") if isinstance(body, dict) else ""
    if status == 401:
        return ApiError(ErrorCode.AUTH_FAILED, "카카오 REST API 키가 올바르지 않습니다.")
    if status == 403:
        hint = " Kakao Developers 에서 카카오맵 사용 설정을 켜세요." if "disabled" in msg.lower() else ""
        return ApiError(ErrorCode.AUTH_FAILED, "카카오 로컬 API 사용 권한이 없습니다." + hint)
    if status == 400:
        return ApiError(ErrorCode.INVALID_INPUT, "카카오 로컬 API 요청 값이 올바르지 않습니다.")
    if status == 429:
        return ApiError(ErrorCode.RATE_LIMITED, "카카오 로컬 API 호출 한도를 넘었습니다.")
    return ApiError(ErrorCode.UPSTREAM_ERROR, f"카카오 로컬 API 오류 (HTTP {status}).")


def _call(endpoint: str, params: dict[str, Any], settings: Settings) -> tuple[dict, bool]:
    key = require_key(settings.kakao_rest_api_key, "KAKAO_REST_API_KEY")
    res = call_api(
        ApiRequest(api=API, endpoint=endpoint, url=f"{BASE}/{endpoint.replace('_', '/')}.json",
                   params=params, headers={"Authorization": f"KakaoAK {key}"}),
        parse_error, settings,
    )
    return res.data, res.cached


# ---- 변환 ----

def to_place(doc: dict) -> dict:
    road = doc.get("road_address") or {}
    return {
        "name": doc.get("place_name") or doc.get("address_name"),
        "address": doc.get("road_address_name") or road.get("address_name") or doc.get("address_name"),
        "lat": float(doc["y"]),
        "lng": float(doc["x"]),
        "place_url": doc.get("place_url"),
    }


def distance_m(a: dict, b: dict) -> float:
    """두 좌표 사이 거리(m). 하버사인."""
    r = 6_371_000
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lng"] - a["lng"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def pick_place(query: str, places: list[dict]) -> dict | None:
    """하나로 특정할 수 있으면 그 장소, 아니면 None (→ AMBIGUOUS).

    1) 1곳뿐  2) 이름이 질의와 정확히 같은 곳이 1곳  3) 모든 후보가 첫 후보에서 500m 안
    """
    if len(places) == 1:
        return places[0]
    exact = [p for p in places if _norm(p["name"]) == _norm(query)]
    if len(exact) == 1:
        return exact[0]
    if all(distance_m(places[0], p) <= SAME_PLACE_RADIUS_M for p in places[1:]):
        return places[0]
    return None


# ---- Tool ----

@safe_tool
def geocode_place(query: str, settings: Settings | None = None) -> ToolResult:
    """T3. 주소 검색 → 0건이면 키워드 검색. 여러 곳이고 구분할 수 없으면 AMBIGUOUS."""
    s = settings or get_settings()
    args = GeocodeInput(query=query)

    data, cached = _call("search_address", {"query": args.query}, s)
    source = "address"
    docs = data.get("documents", [])
    if not docs:
        data, cached = _call("search_keyword", {"query": args.query, "size": KEYWORD_SIZE}, s)
        source = "keyword"
        docs = data.get("documents", [])
    if not docs:
        raise ApiError(ErrorCode.NO_RESULT, f"'{args.query}' 에 해당하는 주소·장소를 찾지 못했습니다.")

    places = [to_place(d) for d in docs]
    chosen = pick_place(args.query, places)
    if chosen is None:
        candidates = places[:AMBIGUOUS_CANDIDATES]
        names = ", ".join(f"{p['name']}({p['address']})" for p in candidates)
        raise ApiError(ErrorCode.AMBIGUOUS, f"'{args.query}' 후보가 여러 곳입니다: {names}",
                       details={"candidates": candidates})
    return ToolResult.success({"places": [chosen], "source": source}, cached=cached)


@safe_tool
def search_lodging_area(center: LatLng | dict, radius_m: int = 1000, settings: Settings | None = None) -> ToolResult:
    """T5. 반경 안 숙박(AD5) 장소 수와 예시. 가격은 없다 (숙소와 가격을 임의로 묶지 않음)."""
    s = settings or get_settings()
    args = LodgingInput(center=center, radius_m=radius_m)

    data, cached = _call("search_category", {
        "category_group_code": "AD5",
        "x": args.center.lng, "y": args.center.lat,
        "radius": args.radius_m, "size": 15, "sort": "distance",
    }, s)
    docs = data.get("documents", [])
    if not docs:
        raise ApiError(ErrorCode.NO_RESULT, f"반경 {args.radius_m}m 안에 숙박 장소가 없습니다.")

    samples = [
        {**{k: v for k, v in to_place(d).items() if k in ("name", "address", "place_url")},
         "distance_m": int(d["distance"]) if d.get("distance") else None}
        for d in docs[:LODGING_SAMPLES]
    ]
    return ToolResult.success(
        {"count": data.get("meta", {}).get("total_count", len(docs)), "radius_m": args.radius_m, "samples": samples},
        cached=cached,
    )
