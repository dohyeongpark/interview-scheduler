"""3. ODsay 대중교통 API 점검 — T1 search_intercity_routes, T2 get_timetable, T4 search_city_route.

근거: ODsay LAB 가이드·API Reference (2026-11-18 확인)
- 공통: GET https://api.odsay.com/v1/api/<name>?apiKey=...  (키의 특수문자는 URL 인코딩 — requests 가 처리)
- searchPubTransPathT: SX/SY/EX/EY(경도/위도), OPT, SearchType, SearchPathType
  · 도시 간 결과는 도시 간 구간만 준다 → 출발지→터미널, 터미널→도착지는 도시 내 길찾기를 따로 해야 함 (T4)
  · path[].pathType 11 열차 / 12 고속·시외버스 / 13 항공 / 20 복합
  · subPath[].trafficType 4 열차 / 5 고속버스 / 6 시외버스 / 7 항공, startID·endID = 역/터미널 코드
  · 도시 간 info 의 요금은 totalPayment (도시 내는 payment)
- trainServiceTime(startStationID, endStationID): station[] departureTime, arrivalTime, runDay,
  generalFare{weekday,weekend,holiday}, fare{general,...}
- searchInterBusSchedule(startStationID, endStationID, stationClass 4 고속 / 6 시외): 권장 API
  schedule[] busClass, departureTime, wasteTime, fare. "제공 데이터는 금요일 기준"
- 오류 코드: 500 서버 오류, -8 형식·범위 오류, -9 필수값 누락,
  3/4/5 출발·도착 정류장 없음, 6 서비스 지역 아님, -98 700m 이내, -99 검색결과 없음

Basic 요금제는 하루 30건. 전체 실행 약 11건. --only 로 나눠 돌리세요.

실행: python check_odsay.py [--only intercity,timetable,city,errors]
"""
from __future__ import annotations

import argparse
from collections import Counter
from typing import Any

import requests

from common import Checker, SkipCheck, env, save_json, show

BASE = "https://api.odsay.com/v1/api"

# 테스트 좌표 (lat, lng)
DAEGU_BANWOLDANG = (35.8655, 128.5936)   # 출발지: 대구 반월당
SEOUL_STATION = (37.5547, 126.9707)      # 도착 터미널 예: 서울역
GANGNAM_STATION = (37.4979, 127.0276)    # 면접장 예: 강남역

PATH_TYPE = {1: "지하철", 2: "버스", 3: "버스+지하철", 11: "열차", 12: "고속/시외버스", 13: "항공", 20: "시외교통 복합"}
TRAFFIC_TYPE = {1: "지하철", 2: "버스", 3: "도보", 4: "열차", 5: "고속버스", 6: "시외버스", 7: "항공"}
TRAIN_TYPE = {1: "KTX", 2: "새마을", 3: "무궁화", 4: "누리로", 5: "통근", 6: "ITX", 7: "ITX-청춘", 8: "SRT"}
BUS_CLASS = {1: "일반", 2: "우등", 3: "프리미엄", 4: "심야 일반", 5: "심야 우등", 6: "심야 프리미엄",
             7: "주말 프리미엄", 8: "주말심야 프리미엄"}
INTERCITY_TRAFFIC = {4, 5, 6, 7}

# ODsay 오류 코드 → SPEC §4.2 실패 코드
ERROR_MAP = {
    "-8": "INVALID_INPUT", "-9": "INVALID_INPUT", "-98": "INVALID_INPUT",
    "3": "NO_RESULT", "4": "NO_RESULT", "5": "NO_RESULT", "-99": "NO_RESULT",
    "6": "NO_SERVICE",
}

calls = 0
auth_failed = False


class OdsayError(Exception):
    def __init__(self, code: str, msg: str):
        self.code, self.msg = str(code), msg
        super().__init__(f"code={self.code} msg={msg} → {self.spec_code}")

    @property
    def spec_code(self) -> str:
        if self.code == "500":
            # 인증 실패도 500 으로 온다 → 메시지로 구분
            return "AUTH_FAILED" if "ApiKeyAuth" in self.msg else "UPSTREAM_ERROR"
        return ERROR_MAP.get(self.code, "UPSTREAM_ERROR")


def call(path: str, api_key: str | None = None, **params: Any) -> dict:
    """ODsay 호출. 오류 응답({"error": ...})은 OdsayError 로 바꾼다."""
    global calls, auth_failed
    own_key = api_key is None
    if own_key and auth_failed:
        raise SkipCheck("키 인증 실패 — 호출 한도를 아끼려고 나머지 호출을 건너뜀")
    calls += 1
    params["apiKey"] = api_key if api_key is not None else env("ODSAY_API_KEY")
    try:
        return _request(path, params)
    except OdsayError as e:
        if own_key and e.spec_code == "AUTH_FAILED":
            auth_failed = True
            print(AUTH_HELP)
        raise


AUTH_HELP = """
    ! ODsay 키 인증 실패. 확인할 것:
      1) 애플리케이션 설정 → 서비스 플랫폼 환경에서 'Server' 를 체크하고 이 PC 의 공인 IP 를 등록했는가
         (URI 플랫폼 키는 서버 호출에 쓸 수 없음. 공인 IP 확인: curl https://api.ipify.org)
      2) .env 에 넣은 키가 'Server' 플랫폼의 키인가 (플랫폼마다 키가 따로 발급됨)
      3) 설정 변경 직후라면 최대 1분 뒤 다시 실행
      4) 키를 공백·따옴표 없이 콘솔에 표시된 그대로 넣었는가
"""


def _request(path: str, params: dict) -> dict:
    r = requests.get(f"{BASE}/{path}", params=params, timeout=10)
    try:
        data = r.json()
    except ValueError:
        raise OdsayError(f"HTTP{r.status_code}", r.text[:200])
    if "error" in data:
        # 문서에 오류 JSON 모양이 없어 두 형태를 모두 받는다 (실제 확인: {"error":[{"code","message"}]})
        err = data["error"]
        err = err[0] if isinstance(err, list) else err
        raise OdsayError(err.get("code", "?"), err.get("msg") or err.get("message", ""))
    return data


def route(start: tuple[float, float], end: tuple[float, float], **extra: Any) -> dict:
    (sy, sx), (ey, ex) = start, end
    return call("searchPubTransPathT", SX=sx, SY=sy, EX=ex, EY=ey, **extra)


def print_city_path(p: dict) -> None:
    info = p["info"]
    show("총 소요/요금/환승", f"{info.get('totalTime')}분 / {info.get('payment')}원 / "
         f"버스{info.get('busTransitCount')}+지하철{info.get('subwayTransitCount')}", 6)
    for s in p.get("subPath", []):
        t = s.get("trafficType")
        if t == 3:
            show("·", f"도보 {s.get('sectionTime')}분 {s.get('distance')}m", 8)
            continue
        lane = (s.get("lane") or [{}])[0]
        name = lane.get("name") or lane.get("busNo") or "?"
        show("·", f"{TRAFFIC_TYPE.get(t, t)}({name}) {s.get('startName')}→{s.get('endName')} {s.get('sectionTime')}분", 8)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="intercity,timetable,city,errors",
                    help="실행할 구간 (쉼표 구분): intercity,timetable,city,errors")
    ap.add_argument("--train", nargs=2, metavar=("FROM_ID", "TO_ID"), help="열차 역 ID 직접 지정 (T1 생략 시)")
    ap.add_argument("--bus", nargs=3, metavar=("FROM_ID", "TO_ID", "CLASS"),
                    help="버스 터미널 ID 와 stationClass(4 고속 / 6 시외) 직접 지정")
    args = ap.parse_args()
    only = set(args.only.split(","))
    key = env("ODSAY_API_KEY")
    if "%" in key:
        print("  ! 키에 '%' 가 있습니다. 이미 URL 인코딩된 키면 이중 인코딩됩니다 — 콘솔에 표시된 원래 키를 넣으세요.")

    c = Checker("ODsay API")
    # T1 → T2 로 넘기는 값
    ctx: dict[str, Any] = {"train": tuple(args.train) if args.train else None,
                           "bus": (args.bus[0], args.bus[1], int(args.bus[2])) if args.bus else None}

    # ---- T1 도시 간 길찾기 ----
    def intercity():
        data = route(DAEGU_BANWOLDANG, GANGNAM_STATION)
        save_json("odsay_intercity", data)
        res = data["result"]
        paths = res.get("path", [])
        show("searchType (0 도시내 / 1 도시간 직통 / 2 도시간 환승)", res.get("searchType"))
        show("결과 수 train/bus/air/mixed",
             f"{res.get('trainCount')}/{res.get('busCount')}/{res.get('airCount')}/{res.get('mixedCount')}")
        show("pathType 분포", {PATH_TYPE.get(k, k): v for k, v in Counter(p.get("pathType") for p in paths).items()})
        if res.get("searchType") == 0:
            print("    ! 도시 내 결과가 왔습니다. 도시 간 결과를 기대했으므로 좌표·SearchType 을 확인하세요.")
        for p in paths[:6]:
            info = p["info"]
            print(f"    - {PATH_TYPE.get(p.get('pathType'), p.get('pathType'))}: "
                  f"{info.get('totalTime')}분, totalPayment {info.get('totalPayment')}원, 환승 {info.get('transitCount')}")
            for s in p.get("subPath", []):
                t = s.get("trafficType")
                if t not in INTERCITY_TRAFFIC:
                    continue
                kind = TRAIN_TYPE.get(s.get("trainType"), "") if t == 4 else ""
                show(f"{TRAFFIC_TYPE.get(t, t)} {kind}".strip(),
                     f"{s.get('startName')}({s.get('startID')}) → {s.get('endName')}({s.get('endID')}) "
                     f"{s.get('sectionTime')}분 {s.get('payment')}원  좌표 {s.get('startY')},{s.get('startX')}", 8)
                if t == 4 and ctx["train"] is None:
                    ctx["train"] = (s["startID"], s["endID"])
                if t in (5, 6) and ctx["bus"] is None:
                    ctx["bus"] = (s["startID"], s["endID"], 4 if t == 5 else 6)
        show("T2 로 넘길 ID", {k: v for k, v in ctx.items() if v})

    # ---- T2 운행정보 (가는 편 + 귀가 방향) ----
    def train_timetable():
        if not ctx["train"]:
            raise SkipCheck("열차 역 ID 없음 (intercity 를 함께 돌리거나 --train 지정)")
        start, end = ctx["train"]
        for label, (s, e) in (("가는 편", (start, end)), ("귀가 방향", (end, start))):
            try:
                data = call("trainServiceTime", startStationID=s, endStationID=e)
            except OdsayError as err:
                show(label, err)
                continue
            save_json(f"odsay_train_{'go' if label == '가는 편' else 'back'}", data)
            res = data["result"]
            items = res.get("station", [])
            print(f"    [{label}] {res.get('startStationName')}({s}) → {res.get('endStationName')}({e})  편 수 {len(items)}")
            no_fare = 0
            for it in items:
                gf = it.get("generalFare") or {}
                if not any(gf.get(k) for k in ("weekday", "weekend", "holiday")):
                    no_fare += 1
            for it in items[:5]:
                gf = it.get("generalFare") or {}
                show("-", f"{it.get('trainClass')} {it.get('trainNo')}  {it.get('departureTime')}→{it.get('arrivalTime')} "
                     f"({it.get('wasteTime')})  운행 {it.get('runDay')}  일반실 평일/주말/공휴일 "
                     f"{gf.get('weekday')}/{gf.get('weekend')}/{gf.get('holiday')}", 6)
            show("일반실 요금이 빈 편 수 (→ NO_FARE)", no_fare, 6)

    def bus_timetable():
        if not ctx["bus"]:
            raise SkipCheck("버스 터미널 ID 없음 (T1 결과에 버스가 없거나 --bus 미지정)")
        start, end, cls = ctx["bus"]
        for label, (s, e) in (("가는 편", (start, end)), ("귀가 방향", (end, start))):
            try:
                data = call("searchInterBusSchedule", startStationID=s, endStationID=e, stationClass=cls)
            except OdsayError as err:
                show(label, err)
                continue
            save_json(f"odsay_bus_{'go' if label == '가는 편' else 'back'}", data)
            res = data["result"]
            items = res.get("schedule", [])
            print(f"    [{label}] {res.get('startStationName')}({s}) → {res.get('endStationName')}({e}) "
                  f"stationClass {res.get('stationClass')}  첫차 {res.get('firstTime')} 막차 {res.get('lastTime')}  편 수 {len(items)}")
            for it in items[:5]:
                show("-", f"{BUS_CLASS.get(it.get('busClass'), it.get('busClass'))}  {it.get('departureTime')}  "
                     f"{it.get('wasteTime')}분  {it.get('fare')}원", 6)
            show("요금 없는 편 수 (→ NO_FARE)", sum(1 for it in items if not it.get("fare")), 6)
        print("    → 버스 시간표는 '금요일 기준' 데이터 → meta.basis 에 표시")

    # ---- T4 도시 내 길찾기 ----
    def city():
        for tag, label, (a, b) in (("go", "서울역→강남역", (SEOUL_STATION, GANGNAM_STATION)),
                                   ("back", "강남역→서울역 (귀가, 따로 호출)", (GANGNAM_STATION, SEOUL_STATION))):
            data = route(a, b)
            save_json(f"odsay_city_{tag}", data)
            paths = data["result"].get("path", [])
            print(f"    [{label}] 경로 {len(paths)}개, 최단:")
            if paths:
                print_city_path(min(paths, key=lambda p: p["info"]["totalTime"]))

    # ---- 실패 응답 ----
    def expect_error(fn, expected: set[str]):
        def run():
            try:
                data = fn()
            except OdsayError as e:
                show("오류", e)
                assert e.code in expected or e.spec_code in expected, f"기대 {expected}, 실제 {e.code}/{e.spec_code}"
                return
            save_json("odsay_unexpected_ok", data)
            raise AssertionError("오류를 기대했지만 정상 응답")
        return run

    if "intercity" in only:
        c.run("T1 도시 간 길찾기 (대구 반월당 → 강남역)", intercity)
    if "timetable" in only:
        c.run("T2 열차 운행정보 (trainServiceTime)", train_timetable)
        c.run("T2 고속/시외버스 운행정보 (searchInterBusSchedule)", bus_timetable)
    if "city" in only:
        c.run("T4 도시 내 길찾기 (양방향)", city)
    if "errors" in only:
        c.run("[기대 실패] 출발=도착 → -98 (700m 이내)",
              expect_error(lambda: route(GANGNAM_STATION, GANGNAM_STATION), {"-98"}))
        c.run("[기대 실패] 바다 좌표 → 3/4/5/6/-99",
              expect_error(lambda: route((34.0, 124.5), GANGNAM_STATION), {"3", "4", "5", "6", "-99"}))
        c.run("[기대 실패] 필수값 누락 → -9",
              expect_error(lambda: call("trainServiceTime", startStationID="3300128"), {"-9", "-8"}))
        c.run("[기대 실패] 잘못된 API 키 → AUTH_FAILED",
              expect_error(lambda: call("searchPubTransPathT", api_key="invalid-key",
                                        SX=SEOUL_STATION[1], SY=SEOUL_STATION[0],
                                        EX=GANGNAM_STATION[1], EY=GANGNAM_STATION[0]), {"AUTH_FAILED"}))

    print(f"\n  이번 실행 ODsay 호출 수: {calls}건 (Basic 하루 30건)")
    c.summary()


if __name__ == "__main__":
    main()
