"""ODsay Tool — T1 search_intercity_routes, T2 get_timetable, T4 search_city_route (SPEC §4.3, FR-02~FR-04).

API 점검 결과 (PLAN §2 A~F)
- Flex 요금제: 건당 25원 → 캐시·픽스처 필수
- T1(searchPubTransPathT)이 대구→강남에 후보 18개 → (수단, 출발, 도착)으로 중복 제거 후 수단별 상위 2쌍. 항공·복합 제외
- 열차(trainServiceTime)는 날짜 입력이 없음 → runDay 로 요일 필터, generalFare 평일/주말 선택. 요금이 문자열
- 버스(searchInterBusSchedule)는 도착 시각 없이 wasteTime(분)만, 금요일 기준 데이터, 24시 넘는 시각(25:30)
- 오류: {"error": [{"code", "message"}]}. 키 오류도 code 500 → 메시지로 구분
"""
from __future__ import annotations

import math
from datetime import date as Date
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from app.agents.timeutil import at
from app.config import TZ, Settings, get_settings
from app.schemas.tool import ErrorCode, LatLng, ToolResult
from app.tools.base import ApiError, require_key, safe_tool
from app.tools.http import ApiRequest, call_api

BASE = "https://api.odsay.com/v1/api"
API = "odsay"

TOP_PER_MODE = 2
CITY_MIN_PER_KM = 3          # 후보 순위용 시내 이동 추정: 직선 1km 당 3분(≈ 시속 20km) [가정]
FAR_ACCESS_KM = 20           # 출발역이 이 거리와 (가장 가까운 출발역 거리 × 2) 중 큰 값보다 멀면 제외 [가정]
FAR_ACCESS_RATIO = 2
WEEKDAYS = "월화수목금토일"   # date.weekday() 순서
# ODsay 는 구미→대구처럼 광역 시내버스가 이어지는 구간을 '도시 안 이동'(searchType 0)으로 돌려준다 (145분·48km 시내버스 환승).
# 시내 경로가 이만큼 길면 도시 간(열차·고속·시외버스)이 더 맞을 수 있어 SearchType=1 로 도시 간 후보를 다시 조회한다 [사용 후 수정 2026-11-20]
CITY_TRIP_LONG_MIN = 100     # 시내 최단 경로가 이 분 이상이면
CITY_TRIP_LONG_M = 40_000    # 또는 경로 거리가 이 m 이상이면 도시 간 후보를 확인
WALK_M_PER_MIN = 67          # 도보 4km/h [가정]
WALK_DETOUR = 1.3            # 직선 거리 대비 실제 도보 거리 [가정]


class Mode(str, Enum):
    TRAIN = "TRAIN"
    EXPRESS_BUS = "EXPRESS_BUS"
    INTERCITY_BUS = "INTERCITY_BUS"


TRAFFIC_TO_MODE = {4: Mode.TRAIN, 5: Mode.EXPRESS_BUS, 6: Mode.INTERCITY_BUS}
BUS_STATION_CLASS = {Mode.EXPRESS_BUS: 4, Mode.INTERCITY_BUS: 6}
TRAIN_TYPE = {1: "KTX", 2: "새마을", 3: "무궁화", 4: "누리로", 5: "통근", 6: "ITX", 7: "ITX-청춘", 8: "SRT"}
BUS_CLASS = {1: "일반", 2: "우등", 3: "프리미엄", 4: "심야 일반", 5: "심야 우등", 6: "심야 프리미엄",
             7: "주말 프리미엄", 8: "주말심야 프리미엄"}
CITY_TRAFFIC = {1: "SUBWAY", 2: "BUS", 3: "WALK"}

# ODsay 오류 코드 → SPEC §4.2 (점검 README §3-4)
ERROR_MAP = {
    "-8": ErrorCode.INVALID_INPUT, "-9": ErrorCode.INVALID_INPUT, "-98": ErrorCode.INVALID_INPUT,
    "3": ErrorCode.NO_RESULT, "4": ErrorCode.NO_RESULT, "5": ErrorCode.NO_RESULT, "-99": ErrorCode.NO_RESULT,
    "6": ErrorCode.NO_SERVICE,
}


# ---- 입력 모델 ----

class IntercityInput(BaseModel):
    origin: LatLng = Field(description="출발지(집) 좌표")
    destination: LatLng = Field(description="면접장 좌표")


class TimetableInput(BaseModel):
    mode: Mode = Field(description="T1 후보의 mode")
    from_terminal_id: int = Field(description="출발 역·터미널 ID (T1 from_terminal.id). 귀가편은 T1 의 to/from 을 뒤집는다")
    to_terminal_id: int = Field(description="도착 역·터미널 ID")
    date: Date | None = Field(default=None, description="이용 날짜. 생략하면 오늘")


class CityRouteInput(BaseModel):
    from_: LatLng = Field(alias="from", description="출발 좌표")
    to: LatLng = Field(description="도착 좌표")

    model_config = {"populate_by_name": True}


# ---- 호출 ----

def parse_error(status: int, body: Any) -> ApiError | None:
    if isinstance(body, dict) and "error" in body:
        err = body["error"]
        err = (err[0] if err else {}) if isinstance(err, list) else err
        code = str(err.get("code", ""))
        msg = err.get("msg") or err.get("message") or ""
        if code == "500":
            if "ApiKeyAuth" in msg:
                return ApiError(ErrorCode.AUTH_FAILED,
                                "ODsay 키 인증에 실패했습니다. Server 플랫폼 키와 등록된 공인 IP 를 확인하세요.")
            return ApiError(ErrorCode.UPSTREAM_ERROR, "ODsay 서버 오류입니다.")
        if code == "-98":
            return ApiError(ErrorCode.INVALID_INPUT, "출발지와 도착지가 700m 이내입니다.", details={"odsay_code": code})
        mapped = ERROR_MAP.get(code, ErrorCode.UPSTREAM_ERROR)
        return ApiError(mapped, f"ODsay: {msg or '오류'} (code {code})", details={"odsay_code": code})
    if status != 200:
        return ApiError(ErrorCode.UPSTREAM_ERROR, f"ODsay 오류 (HTTP {status}).")
    return None


def _call(endpoint: str, params: dict[str, Any], settings: Settings) -> tuple[dict, bool]:
    key = require_key(settings.odsay_api_key, "ODSAY_API_KEY")
    res = call_api(
        ApiRequest(api=API, endpoint=endpoint, url=f"{BASE}/{endpoint}", params=params, secret_params={"apiKey": key}),
        parse_error, settings,
    )
    return res.data.get("result", {}), res.cached


def _route_params(a: LatLng, b: LatLng) -> dict[str, float]:
    return {"SX": a.lng, "SY": a.lat, "EX": b.lng, "EY": b.lat}


# ---- 시각 ----
# at() 은 app.agents.timeutil 에 있다 (24시 이상 시각 처리).

def runs_on(run_day: str, day: Date) -> bool | None:
    """운행 요일 문자열이 그 날짜를 포함하는가. 해석할 수 없으면 None."""
    rd = (run_day or "").replace(" ", "")
    if rd in ("", "매일"):
        return True
    if rd == "평일":
        return day.weekday() < 5
    if rd == "주말":
        return day.weekday() >= 5
    if all(ch in WEEKDAYS for ch in rd):
        return WEEKDAYS[day.weekday()] in rd
    return None


def _krw(value: Any) -> int | None:
    try:
        n = int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


# ---- T1 ----

def _terminal(sp: dict, side: str) -> dict:
    return {"id": sp[f"{side}ID"], "name": sp[f"{side}Name"], "lat": sp.get(f"{side}Y"), "lng": sp.get(f"{side}X")}


def _km(a: LatLng | None, terminal: dict) -> float | None:
    if a is None or terminal.get("lat") is None or terminal.get("lng") is None:
        return None
    return _straight_m(a, LatLng(lat=terminal["lat"], lng=terminal["lng"])) / 1000


def _city_estimate_min(km: float | None) -> int | None:
    """역·터미널까지 시내 이동 추정(분). 순위용이며 실제 시간은 T4 로 구한다."""
    return None if km is None else math.ceil(km * CITY_MIN_PER_KM)


def _drop_far_origins(cands: list[dict], excluded: list[dict]) -> list[dict]:
    """출발역이 비정상적으로 먼 후보를 제외 목록으로 옮긴다."""
    known = [c["access_km"] for c in cands if c["access_km"] is not None]
    if not known:
        return cands
    limit = max(FAR_ACCESS_KM, min(known) * FAR_ACCESS_RATIO)
    kept = []
    for c in cands:
        if c["access_km"] is not None and c["access_km"] > limit:
            excluded.append({
                "kind": c["mode"],
                "reason": f"출발역 {c['from_terminal']['name']}이 출발지에서 약 {c['access_km']:.0f}km 떨어져 있음 "
                          f"(기준 {limit:.0f}km)",
            })
        else:
            kept.append(c)
    return kept


def build_candidates(result: dict, origin: LatLng | None = None,
                     destination: LatLng | None = None) -> tuple[list[dict], list[dict]]:
    """T1 응답 → (수단별 상위 후보, 제외 목록).

    순위 = 도시 간 소요 + 출발지→출발역 추정 + 도착역→도착지 추정 (rank_minutes).
    출발역이 max(20km, 가장 가까운 출발역 거리 × 2) 보다 멀면 제외한다.
    """
    best: dict[tuple, dict] = {}
    excluded: list[dict] = []
    for path in result.get("path", []):
        inter = [sp for sp in path.get("subPath", []) if sp.get("trafficType") in (4, 5, 6, 7)]
        if path.get("pathType") == 13 or any(sp["trafficType"] == 7 for sp in inter):
            excluded.append({"kind": "AIR", "reason": "항공 경로는 MVP 범위 밖"})
            continue
        if path.get("pathType") == 20 or len(inter) != 1:
            excluded.append({"kind": "MIXED", "reason": "도시 간 수단을 갈아타는 복합 경로는 MVP 범위 밖"})
            continue
        sp = inter[0]
        mode = TRAFFIC_TO_MODE[sp["trafficType"]]
        from_t, to_t = _terminal(sp, "start"), _terminal(sp, "end")
        access_km = _km(origin, from_t)
        access = _city_estimate_min(access_km)
        egress = _city_estimate_min(_km(destination, to_t))
        cand = {
            "mode": mode.value,
            "train_type": TRAIN_TYPE.get(sp.get("trainType")) if mode is Mode.TRAIN else None,
            "from_terminal": from_t,
            "to_terminal": to_t,
            "duration_min": sp.get("sectionTime"),
            "base_fare_krw": _krw(sp.get("payment")),
            "access_estimate_min": access,
            "egress_estimate_min": egress,
            "rank_minutes": sp.get("sectionTime", 0) + (access or 0) + (egress or 0),
            "access_km": access_km,
        }
        key = (mode, sp["startID"], sp["endID"])
        if key not in best or cand["duration_min"] < best[key]["duration_min"]:
            best[key] = cand

    pool = _drop_far_origins(list(best.values()), excluded)
    candidates: list[dict] = []
    for mode in Mode:
        same = sorted((c for c in pool if c["mode"] == mode.value), key=lambda c: c["rank_minutes"])
        candidates.extend(same[:TOP_PER_MODE])
    for c in candidates:
        c.pop("access_km")
    return candidates, excluded


def _city_trip_is_long(result: dict) -> bool:
    """ODsay 시내(searchType 0) 결과의 최단 경로가 도시 간 이동 수준으로 긴가."""
    infos = [p.get("info") or {} for p in result.get("path") or []]
    if not infos:
        return False
    best = min(infos, key=lambda i: i.get("totalTime", 1e9))
    return best.get("totalTime", 0) >= CITY_TRIP_LONG_MIN or best.get("totalDistance", 0) >= CITY_TRIP_LONG_M


@safe_tool
def search_intercity_routes(origin: LatLng | dict, destination: LatLng | dict,
                            settings: Settings | None = None) -> ToolResult:
    """T1. 도시 간 수단·터미널 쌍 후보. 같은 도시면 candidates 가 비고 same_city=true.

    ODsay 가 시내(searchType 0)로 답해도 그 경로가 너무 길면(CITY_TRIP_LONG_*) SearchType=1 로 도시 간 후보를 다시 조회하고,
    후보가 있으면 도시 간으로 본다 (구미→대구). 후보가 없으면 같은 도시로 둔다.
    """
    s = settings or get_settings()
    args = IntercityInput(origin=origin, destination=destination)
    params = _route_params(args.origin, args.destination)
    result, cached = _call("searchPubTransPathT", params, s)

    if result.get("searchType") == 0 and _city_trip_is_long(result):
        try:
            inter, inter_cached = _call("searchPubTransPathT", {**params, "SearchType": 1}, s)
        except ApiError:
            inter, inter_cached = None, cached
        if inter and inter.get("searchType") != 0:
            candidates, excluded = build_candidates(inter, args.origin, args.destination)
            if candidates:
                return ToolResult.success({"same_city": False, "candidates": candidates, "excluded": excluded},
                                          cached=cached and inter_cached,
                                          basis="시내 경로가 길어(광역 시내버스) 도시 간 경로로 다시 조회")

    if result.get("searchType") == 0:
        return ToolResult.success({"same_city": True, "candidates": [], "excluded": []}, cached=cached,
                                  basis="같은 도시 안 이동 — search_city_route 를 쓰세요")
    candidates, excluded = build_candidates(result, args.origin, args.destination)
    if not candidates:
        raise ApiError(ErrorCode.NO_SERVICE, "열차·고속버스·시외버스로 가는 도시 간 경로가 없습니다.",
                       details={"excluded": excluded})
    return ToolResult.success({"same_city": False, "candidates": candidates, "excluded": excluded}, cached=cached)


# ---- T2 ----

def _train_services(result: dict, day: Date) -> tuple[list[dict], int]:
    weekend = day.weekday() >= 5
    services, unknown_days = [], 0
    for it in result.get("station", []):
        runs = runs_on(it.get("runDay", ""), day)
        if runs is False:
            continue
        if runs is None:
            unknown_days += 1
        dep = at(day, it["departureTime"])
        arr = at(day, it["arrivalTime"])
        if arr < dep:
            arr += timedelta(days=1)
        fare = it.get("generalFare") or {}
        services.append({
            "service_no": str(it.get("trainNo")),
            "train_or_bus_type": it.get("trainClass"),
            "depart_at": dep.isoformat(),
            "arrive_at": arr.isoformat(),
            "fare_krw": _krw(fare.get("weekend" if weekend else "weekday")),
            "seat_class": "일반실",
            "run_day": it.get("runDay"),
        })
    return services, unknown_days


def _bus_services(result: dict, day: Date) -> list[dict]:
    services = []
    for it in result.get("schedule", []):
        dep = at(day, it["departureTime"])
        services.append({
            "service_no": None,
            "train_or_bus_type": BUS_CLASS.get(it.get("busClass"), str(it.get("busClass"))),
            "depart_at": dep.isoformat(),
            "arrive_at": (dep + timedelta(minutes=int(it.get("wasteTime") or 0))).isoformat(),
            "fare_krw": _krw(it.get("fare")),
            "seat_class": BUS_CLASS.get(it.get("busClass"), str(it.get("busClass"))),
        })
    return services


@safe_tool
def get_timetable(mode: Mode | str, from_terminal_id: int, to_terminal_id: int, date: Date | str | None = None,
                  settings: Settings | None = None) -> ToolResult:
    """T2. 그 날짜에 운행하는 편의 출발·도착 시각과 요금. 요금이 없으면 fare_krw=null (판단 보류)."""
    s = settings or get_settings()
    args = TimetableInput(mode=mode, from_terminal_id=from_terminal_id, to_terminal_id=to_terminal_id, date=date)
    day = args.date or datetime.now(TZ).date()
    weekday = WEEKDAYS[day.weekday()]

    if args.mode is Mode.TRAIN:
        result, cached = _call("trainServiceTime",
                               {"startStationID": args.from_terminal_id, "endStationID": args.to_terminal_id}, s)
        services, unknown = _train_services(result, day)
        basis = f"정적 열차 시간표 — {day.isoformat()}({weekday}) 운행 요일 기준, {'주말' if day.weekday() >= 5 else '평일'} 요금"
        if unknown:
            basis += f", 운행 요일을 해석하지 못한 {unknown}편 포함"
    else:
        result, cached = _call("searchInterBusSchedule", {
            "startStationID": args.from_terminal_id, "endStationID": args.to_terminal_id,
            "stationClass": BUS_STATION_CLASS[args.mode],
        }, s)
        services = _bus_services(result, day)
        basis = f"금요일 기준 버스 시간표를 {day.isoformat()}({weekday})에 적용"

    if not services:
        raise ApiError(ErrorCode.NO_SERVICE, f"{day.isoformat()}({weekday})에 운행하는 편이 없습니다.")
    services.sort(key=lambda x: x["depart_at"])
    return ToolResult.success({
        "mode": args.mode.value,
        "date": day.isoformat(),
        "from_terminal": {"id": args.from_terminal_id, "name": result.get("startStationName")},
        "to_terminal": {"id": args.to_terminal_id, "name": result.get("endStationName")},
        "services": services,
        "no_fare_count": sum(1 for x in services if x["fare_krw"] is None),
    }, cached=cached, basis=basis)


# ---- T4 ----

def _straight_m(a: LatLng, b: LatLng) -> float:
    r = 6_371_000
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _city_path(path: dict) -> dict:
    info = path["info"]
    legs = []
    for sp in path.get("subPath", []):
        kind = CITY_TRAFFIC.get(sp.get("trafficType"), str(sp.get("trafficType")))
        if kind == "WALK" and not sp.get("sectionTime"):
            continue
        lane = (sp.get("lane") or [{}])[0]
        legs.append({"mode": kind, "name": lane.get("name") or lane.get("busNo"),
                     "duration_min": sp.get("sectionTime", 0)})
    rides = (info.get("busTransitCount") or 0) + (info.get("subwayTransitCount") or 0)
    return {
        "duration_min": info.get("totalTime"),
        "transfers": max(rides - 1, 0),
        "fare_krw": _krw(info.get("payment")),
        "legs": legs,
    }


@safe_tool
def search_city_route(from_: LatLng | dict, to: LatLng | dict, settings: Settings | None = None) -> ToolResult:
    """T4. 도시 안 대중교통 최단 경로. 700m 이내면 도보로 추정한다 (meta.basis 에 표시).

    Agent 입력 이름은 `from` (CityRouteInput alias). 파이썬 예약어라 함수 인자는 from_.
    """
    s = settings or get_settings()
    args = CityRouteInput(from_=from_, to=to)
    try:
        result, cached = _call("searchPubTransPathT", _route_params(args.from_, args.to), s)
    except ApiError as e:
        if (e.details or {}).get("odsay_code") != "-98":
            raise
        walk = math.ceil(_straight_m(args.from_, args.to) * WALK_DETOUR / WALK_M_PER_MIN)
        return ToolResult.success(
            {"duration_min": walk, "transfers": 0, "fare_krw": 0,
             "legs": [{"mode": "WALK", "name": None, "duration_min": walk}]},
            basis="700m 이내 — 직선 거리로 도보 시간 추정",
        )
    if result.get("searchType", 0) != 0:
        raise ApiError(ErrorCode.INVALID_INPUT, "도시 간 이동입니다. search_intercity_routes 를 쓰세요.")
    paths = result.get("path", [])
    if not paths:
        raise ApiError(ErrorCode.NO_RESULT, "도시 안 대중교통 경로를 찾지 못했습니다.")
    best = min(paths, key=lambda p: p["info"].get("totalTime", 1e9))
    return ToolResult.success(_city_path(best), cached=cached)
