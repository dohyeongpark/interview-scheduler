"""동선 안 → 지도용 점·선 (SPEC §6.5 이동 동선 지도). 순수 함수 — 좌표는 판단 노드가 이미 가진 값만 쓴다.

점 4개 (같은 장소의 출·도착은 한 점에 시각 여러 개):
  집            출발 / 도착(귀가편이 있을 때)
  출발 터미널   출발
  도착 터미널   도착 / 귀가 출발(귀가편이 있을 때)
  면접장        도착  (전날 이동 안은 "숙소 근처")
선: 집-출발 터미널(시내, city) · 출발-도착 터미널(도시 간, intercity) · 도착 터미널-면접장(시내, city).
실제 도로 경로는 그리지 않는다(직선). 좌표가 하나라도 없으면 None → 화면은 지도 대신 시각 목록만 보여 준다.
"""
from __future__ import annotations

from typing import Any

from app.agents.judge_options import RouteOption
from app.agents.timeutil import iso


def _ok(p: dict[str, Any] | None) -> bool:
    return bool(p) and p.get("lat") is not None and p.get("lng") is not None  # type: ignore[union-attr]


def _point(key: str, name: str, place: dict[str, Any], times: list[dict[str, str]]) -> dict[str, Any]:
    return {"key": key, "name": name, "lat": round(float(place["lat"]), 6), "lng": round(float(place["lng"]), 6),
            "times": times}


def build_map(option: RouteOption, frm: dict[str, Any] | None, to: dict[str, Any] | None,
              home: dict[str, Any] | None, venue: dict[str, Any] | None) -> dict[str, Any] | None:
    """frm·to = T1 후보의 출발·도착 터미널({name, lat, lng}), home·venue = 집·면접장 좌표({lat, lng})."""
    if not (_ok(frm) and _ok(to) and _ok(home) and _ok(venue)):
        return None
    out = option.outbound
    svc = out.service
    rc = option.return_choice.recommended
    home_times = [{"label": "출발", "at": iso(out.home_depart_at)}]
    to_times = [{"label": "도착", "at": iso(svc.arrive_at)}]
    if rc is not None:
        home_times.append({"label": "도착", "at": iso(rc.home_arrive_at)})
        to_times.append({"label": "귀가 출발", "at": iso(rc.service.depart_at)})
    overnight = option.kind.value == "OVERNIGHT"
    points = [
        _point("home", "집", home, home_times),  # type: ignore[arg-type]
        _point("from", str(frm["name"]), frm, [{"label": "출발", "at": iso(svc.depart_at)}]),  # type: ignore[index,arg-type]
        _point("to", str(to["name"]), to, to_times),  # type: ignore[index,arg-type]
        _point("venue", "숙소 근처" if overnight else "면접장", venue,  # type: ignore[arg-type]
               [{"label": "도착", "at": iso(out.venue_arrive_at)}]),
    ]
    lines = [{"style": "city", "a": 0, "b": 1}, {"style": "intercity", "a": 1, "b": 2}, {"style": "city", "a": 2, "b": 3}]
    return {"points": points, "lines": lines}
