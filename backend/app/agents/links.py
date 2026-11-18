"""예약 링크 (SPEC §7, FR-11). 응답 노드와 계획 화면이 쓴다.

- 코레일: 열차 목록 화면(`/ticket/search/list`)이 URL 쿼리로 조회 조건을 받는다(2026-11-18 확인).
  역 이름만으로 조회됨 — 역 코드 불필요. 사용자 브라우저가 여는 링크일 뿐 서버는 코레일을 호출하지 않는다(NFR-07).
- SRT·고속버스·시외버스: 조건을 담을 수 있는지 미확인 → 기본 예매 페이지 + 조건 문구(`prefilled=False`).

잔여석·실제 운행 여부는 링크를 연 화면에서 사용자가 확인한다(SPEC §1.4).
"""
from __future__ import annotations

from datetime import datetime
from typing import TypedDict
from urllib.parse import urlencode

from app.agents.timeutil import to_kst

__all__ = ["BookingLink", "build_booking_link", "build_korail_link"]

KORAIL_LIST_URL = "https://www.korail.com/ticket/search/list"
HOME = {
    "KORAIL": "https://www.korail.com/ticket/search/general",
    "SRT": "https://etk.srail.kr",
    "KOBUS": "https://www.kobus.co.kr",
    "TMONEY_BUS": "https://txbus.t-money.co.kr",
}
NAME = {"KORAIL": "코레일", "SRT": "SRT", "KOBUS": "고속버스 통합예매", "TMONEY_BUS": "시외버스 통합예매"}
SRT_STATIONS = {"수서", "동탄", "평택지제"}  # SRT 전용역 [가정]: 이 역이 끼면 코레일이 아니라 SRT 에서 예매


class BookingLink(TypedDict):
    provider: str      # KORAIL | SRT | KOBUS | TMONEY_BUS
    label: str         # "코레일에서 조회"
    url: str
    prefilled: bool    # True 면 링크에 구간·날짜·시각이 담겨 있음
    conditions: str    # "동대구 → 서울 · 2026-11-25(수) 07:30 이후 · 어른 1명" — 화면에 항상 함께 표시


def _station(name: str) -> str:
    """ODsay 이름('서울', '동대구역') → 코레일 표기('서울', '동대구')."""
    name = name.strip()
    return name[:-1] if name.endswith("역") and len(name) > 1 else name


def _conditions(from_name: str, to_name: str, depart_at: datetime, adults: int) -> str:
    d = to_kst(depart_at)
    wd = "월화수목금토일"[d.weekday()]
    return f"{from_name} → {to_name} · {d:%Y-%m-%d}({wd}) {d:%H:%M} 이후 · 어른 {adults}명"


def build_korail_link(from_station: str, to_station: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """코레일 열차 목록을 구간·날짜·시각이 채워진 상태로 여는 링크. depart_at 이후 열차가 나온다."""
    d = to_kst(depart_at)
    dep, arr = _station(from_station), _station(to_station)
    query = {
        "txtGoStart": dep,
        "txtGoEnd": arr,
        "txtGoAbrdDt": d.strftime("%Y%m%d"),
        "txtGoHour": d.strftime("%H%M00"),
        "txtPsgFlg_1": str(adults),
    }
    return BookingLink(provider="KORAIL", label="코레일에서 조회", url=f"{KORAIL_LIST_URL}?{urlencode(query)}",
                       prefilled=True, conditions=_conditions(dep, arr, d, adults))


def build_booking_link(mode: str, from_name: str, to_name: str, depart_at: datetime | str,
                       train_type: str | None = None, adults: int = 1) -> BookingLink:
    """T1 후보·선택한 편 → 예약 링크. mode 는 odsay.Mode 값(TRAIN | EXPRESS_BUS | INTERCITY_BUS)."""
    d = to_kst(depart_at)
    if mode == "TRAIN":
        srt = train_type == "SRT" or bool({_station(from_name), _station(to_name)} & SRT_STATIONS)
        if not srt:
            return build_korail_link(from_name, to_name, d, adults)
        provider = "SRT"
        from_name, to_name = _station(from_name), _station(to_name)
    elif mode == "EXPRESS_BUS":
        provider = "KOBUS"
    elif mode == "INTERCITY_BUS":
        provider = "TMONEY_BUS"
    else:
        raise ValueError(f"알 수 없는 수단입니다: {mode!r}")
    return BookingLink(provider=provider, label=f"{NAME[provider]}에서 조회", url=HOME[provider],
                       prefilled=False, conditions=_conditions(from_name, to_name, d, adults))
