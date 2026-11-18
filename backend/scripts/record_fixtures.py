"""테스트 픽스처 녹화 (PLAN §3.1, TOOL_MODE=record).

실제로 호출해서 tests/fixtures/<api>/ 에 원본 응답을 저장한다. 키는 파일에 남지 않는다.
이미 픽스처가 있는 요청은 다시 호출하지 않는다 (다시 받으려면 그 파일을 지운다).
ODsay 는 건당 요금이 들므로 필요한 묶음만 골라 돌린다.

    cd backend
    .venv\\Scripts\\python scripts\\record_fixtures.py kakao
    .venv\\Scripts\\python scripts\\record_fixtures.py s1
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.config import ToolMode, get_settings  # noqa: E402
from app.db import init_db  # noqa: E402
from app.schemas.tool import ToolResult  # noqa: E402
from app.tools import http, kakao, odsay  # noqa: E402

GANGNAM_STATION = {"lat": 37.4979, "lng": 127.0276}
SEA = {"lat": 34.0, "lng": 124.5}

# S1~S3 공통 입력 (SPEC §10.1). 출발지 반월당역, 면접장 테헤란로 212. 시간표 API 는 날짜를 받지 않으므로
# S2(09:00)·S3(08:00) 도 S1 과 같은 요청을 보낸다 → S1 묶음 하나로 세 시나리오를 재생할 수 있다.
S1_ORIGIN = "반월당역"
S1_VENUE = "서울 강남구 테헤란로 212"
S1_DATE = "2026-11-24"

Step = Iterator[tuple[str, ToolResult]]
live_calls: Counter[str] = Counter()


def kakao_set(s) -> Step:
    yield "T3 주소", kakao.geocode_place("서울 강남구 테헤란로 212", settings=s)
    yield "T3 장소명 → 키워드", kakao.geocode_place("멀티캠퍼스 역삼", settings=s)
    yield "T3 역 이름", kakao.geocode_place("동대구역", settings=s)
    yield "T3 여러 곳", kakao.geocode_place("스타벅스", settings=s)
    yield "T3 0건", kakao.geocode_place("zzqx면접장없는장소8841", settings=s)
    yield "T5 강남역 1km", kakao.search_lodging_area(GANGNAM_STATION, 1000, settings=s)
    yield "T5 바다 0건", kakao.search_lodging_area(SEA, 100, settings=s)


def odsay_edge_set(s) -> Step:
    """ODsay 경계 사례. 정상 경로 응답은 api_check/out 에서 옮겨 둠."""
    near_gangnam = {"lat": 37.4985, "lng": 127.0280}  # 강남역에서 약 70m
    yield "T4 700m 이내 → 도보 추정", odsay.search_city_route(GANGNAM_STATION, near_gangnam, settings=s)
    yield "T1 바다 좌표", odsay.search_intercity_routes(SEA, GANGNAM_STATION, settings=s)


def s1_set(s) -> Step:
    """S1~S3 에서 Agent 가 부를 Tool 을 같은 순서로 호출한다 (앞 결과를 다음 입력으로)."""
    origin_r = kakao.geocode_place(S1_ORIGIN, settings=s)
    yield f"T3 출발지 '{S1_ORIGIN}'", origin_r
    venue_r = kakao.geocode_place(S1_VENUE, settings=s)
    yield f"T3 면접장 '{S1_VENUE}'", venue_r
    if not (origin_r.ok and venue_r.ok):
        return
    origin = {k: origin_r.data["places"][0][k] for k in ("lat", "lng")}
    venue = {k: venue_r.data["places"][0][k] for k in ("lat", "lng")}

    t1 = odsay.search_intercity_routes(origin, venue, settings=s)
    yield "T1 도시 간 후보", t1
    if not t1.ok:
        return

    from_terminals: dict[int, dict] = {}
    to_terminals: dict[int, dict] = {}
    for c in t1.data["candidates"]:
        f, t = c["from_terminal"], c["to_terminal"]
        from_terminals[f["id"]], to_terminals[t["id"]] = f, t
        label = f"{c['mode']} {f['name']}→{t['name']}"
        yield f"T2 가는 편 {label}", odsay.get_timetable(c["mode"], f["id"], t["id"], S1_DATE, settings=s)
        yield f"T2 귀가편 {label}", odsay.get_timetable(c["mode"], t["id"], f["id"], S1_DATE, settings=s)

    for f in from_terminals.values():
        xy = {"lat": f["lat"], "lng": f["lng"]}
        yield f"T4 출발지→{f['name']}", odsay.search_city_route(origin, xy, settings=s)
        yield f"T4 {f['name']}→출발지 (귀가)", odsay.search_city_route(xy, origin, settings=s)
    for t in to_terminals.values():
        xy = {"lat": t["lat"], "lng": t["lng"]}
        yield f"T4 {t['name']}→면접장", odsay.search_city_route(xy, venue, settings=s)
        yield f"T4 면접장→{t['name']} (귀가)", odsay.search_city_route(venue, xy, settings=s)

    yield "T5 면접장 1km 숙박", kakao.search_lodging_area(venue, 1000, settings=s)


SETS = {"kakao": kakao_set, "odsay_edge": odsay_edge_set, "s1": s1_set}


def _count_live_calls() -> None:
    real = http.http_get

    def counted(url, params, headers):
        live_calls["odsay" if "odsay" in url else "kakao"] += 1
        return real(url, params, headers)

    http.http_get = counted


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sets", nargs="+", choices=sorted(SETS))
    args = ap.parse_args()

    s = dataclasses.replace(get_settings(), tool_mode=ToolMode.RECORD)
    init_db(s.db_path)
    _count_live_calls()
    print(f"픽스처 저장 위치: {s.fixture_dir}")
    for name in args.sets:
        print(f"\n== {name}")
        for label, r in SETS[name](s):
            summary = ("ok" + (" (기존 픽스처)" if r.meta.cached else "")) if r.ok \
                else f"{r.error.code.value}: {r.error.message[:80]}"
            print(f"  [{label}] {summary}")
    print(f"\n실제 호출: ODsay {live_calls['odsay']}건 (약 {live_calls['odsay'] * 25}원), 카카오 {live_calls['kakao']}건")


if __name__ == "__main__":
    main()
