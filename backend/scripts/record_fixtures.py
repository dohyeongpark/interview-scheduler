"""테스트 픽스처 녹화 (PLAN §3.1, TOOL_MODE=record).

실제로 호출해서 tests/fixtures/<api>/ 에 원본 응답을 저장한다. 키는 파일에 남지 않는다.
ODsay 는 건당 요금이 들므로 필요한 묶음만 골라 돌린다.

    cd backend
    .venv\\Scripts\\python scripts\\record_fixtures.py kakao
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.config import ToolMode, get_settings  # noqa: E402
from app.db import init_db  # noqa: E402
from app.tools import kakao, odsay  # noqa: E402

GANGNAM_STATION = {"lat": 37.4979, "lng": 127.0276}
SEA = {"lat": 34.0, "lng": 124.5}


def kakao_set(s) -> list[tuple[str, Callable]]:
    return [
        ("T3 주소", lambda: kakao.geocode_place("서울 강남구 테헤란로 212", settings=s)),
        ("T3 장소명 → 키워드", lambda: kakao.geocode_place("멀티캠퍼스 역삼", settings=s)),
        ("T3 역 이름", lambda: kakao.geocode_place("동대구역", settings=s)),
        ("T3 여러 곳", lambda: kakao.geocode_place("스타벅스", settings=s)),
        ("T3 0건", lambda: kakao.geocode_place("zzqx면접장없는장소8841", settings=s)),
        ("T5 강남역 1km", lambda: kakao.search_lodging_area(GANGNAM_STATION, 1000, settings=s)),
        ("T5 바다 0건", lambda: kakao.search_lodging_area(SEA, 100, settings=s)),
    ]


def odsay_edge_set(s) -> list[tuple[str, Callable]]:
    """ODsay 경계 사례 (2건, 약 50원). 정상 경로 응답은 api_check/out 에서 옮겨 둠."""
    near_gangnam = {"lat": 37.4985, "lng": 127.0280}  # 강남역에서 약 70m
    return [
        ("T4 700m 이내 → 도보 추정", lambda: odsay.search_city_route(GANGNAM_STATION, near_gangnam, settings=s)),
        ("T1 바다 좌표", lambda: odsay.search_intercity_routes(SEA, GANGNAM_STATION, settings=s)),
    ]


SETS = {"kakao": kakao_set, "odsay_edge": odsay_edge_set}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sets", nargs="+", choices=sorted(SETS))
    args = ap.parse_args()

    base = get_settings()
    s = dataclasses.replace(base, tool_mode=ToolMode.RECORD)
    init_db(s.db_path)
    print(f"픽스처 저장 위치: {s.fixture_dir}")
    for name in args.sets:
        print(f"\n== {name}")
        for label, fn in SETS[name](s):
            r = fn()
            summary = "ok" if r.ok else f"{r.error.code.value}: {r.error.message[:80]}"
            print(f"  [{label}] {summary}")


if __name__ == "__main__":
    main()
