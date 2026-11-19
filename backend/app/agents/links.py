"""예약 링크 (SPEC §7, FR-11). 응답 노드와 계획 화면이 쓴다.

사용자 브라우저가 여는 링크만 만든다. 서버는 예매 사이트를 호출하지 않는다(NFR-07).
잔여석·실제 운행 여부는 링크를 연 화면에서 사용자가 확인한다(SPEC §1.4).

확인 결과 (2026-11-18~19, 공개 페이지만 열어 봄):
- 코레일: 열차 목록 `/ticket/search/list` 가 쿼리로 조건을 받아 바로 조회. 역 이름만으로 됨
- SRT: `selectScheduleList.do` 가 쿼리로 조회 폼을 채움(역 코드·날짜·2시간 단위 시각). 목록은 사용자가 '조회' 를 눌러야 나옴
- KOBUS: `alcnSrch.do` 가 배차 목록을 바로 보여 줌(그날 전체, 시각 필터 없음). 터미널 코드 필요.
  화면 머리의 출발·도착·날짜는 deprNm·arvlNm·deprDtmAll 로 채워지는데, GET 쿼리는 서버가 ISO-8859-1 로
  읽어 한글이 깨진다. POST(UTF-8)는 정상 → 링크(url)는 한글 값을 빼고, 화면용 post_form 에 전부 담는다
- 시외버스(티머니): `readAlcnList.do` 는 POST 전용(GET 405). UTF-8 POST 로 배차 목록이 바로 열리고 정시 단위 시각 필터가 됨.
  터미널 코드 필요 → 링크(url)는 기본 페이지, 화면용 post_form 에 조건을 담는다
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, TypedDict
from urllib.parse import urlencode

from app.agents.timeutil import to_kst

__all__ = ["BookingLink", "PostForm", "build_booking_link", "build_kobus_link", "build_korail_link", "build_srt_link",
           "build_tmoney_link"]

Provider = Literal["KORAIL", "SRT", "KOBUS", "TMONEY_BUS"]
Opens = Literal["LIST", "FORM", "HOME"]

WEEKDAYS = "월화수목금토일"
HOME: dict[str, str] = {
    "KORAIL": "https://www.korail.com/ticket/search/general",
    "SRT": "https://etk.srail.kr",
    "KOBUS": "https://www.kobus.co.kr/mrs/rotinf.do",
    "TMONEY_BUS": "https://txbus.t-money.co.kr",
}
NAME: dict[str, str] = {"KORAIL": "코레일", "SRT": "SRT", "KOBUS": "고속버스 통합예매", "TMONEY_BUS": "시외버스 통합예매"}

KORAIL_LIST_URL = "https://www.korail.com/ticket/search/list"
SRT_SEARCH_URL = "https://etk.srail.kr/hpg/hra/01/selectScheduleList.do"
KOBUS_LIST_URL = "https://www.kobus.co.kr/mrs/alcnSrch.do"
TMONEY_LIST_URL = "https://txbus.t-money.co.kr/otck/readAlcnList.do"

# SRT 메인 페이지 역 선택 목록 (2026-11-19)
SRT_STATION_CODES: dict[str, str] = {
    "경주": "0508", "곡성": "0049", "공주": "0514", "광주송정": "0036", "광명": "0501", "구례구": "0050",
    "김천구미": "0507", "나주": "0037", "남원": "0048", "대전": "0010", "동대구": "0015", "동탄": "0552",
    "마산": "0059", "목포": "0041", "밀양": "0017", "구포": "0019", "물금": "0224", "부산": "0020",
    "서대구": "0506", "서울": "0001", "수서": "0551", "순천": "0051", "여수EXPO": "0053", "여천": "0139",
    "오송": "0297", "울산(통도사)": "0509", "울산": "0509", "익산": "0030", "전주": "0045", "정읍": "0033",
    "진영": "0056", "진주": "0063", "창원": "0057", "창원중앙": "0512", "천안아산": "0502", "평택지제": "0553",
    "포항": "0515",
}

# KOBUS 조회 화면 '주요출발지' (2026-11-19): 코드 → 화면 이름
KOBUS_TERMINALS: dict[str, str] = {
    "010": "서울경부", "021": "센트럴시티(서울)", "032": "동서울", "120": "성남(분당)", "300": "대전복합",
    "310": "천안", "360": "유성", "500": "광주(유·스퀘어)", "602": "전주", "700": "부산", "703": "부산사상",
    "801": "동대구",
}
# ODsay 터미널 이름(접미사 제거 후) → KOBUS 코드. 서울고속버스터미널은 _kobus_code 에서 따로 고른다
KOBUS_ALIASES: dict[str, str] = {
    "서울경부": "010", "센트럴시티": "021", "센트럴시티(서울)": "021", "동서울": "032", "성남": "120",
    "성남(분당)": "120", "대전복합": "300", "천안": "310", "유성": "360", "광주": "500", "광주(유·스퀘어)": "500",
    "전주": "602", "부산": "700", "부산사상": "703", "동대구": "801",
}
SEOUL_EXPRESS = "서울"  # '서울고속버스터미널' 접미사 제거 결과
HONAM_KOBUS = {"500", "602"}  # 이쪽과 잇는 서울고속버스터미널은 호남선(센트럴시티) [가정]
# 티머니 메인 '주요 출발지' (2026-11-19): 이름 → 코드
TMONEY_TERMINALS: dict[str, str] = {
    "동서울": "0511601", "원주": "2638201", "인천공항1터미널": "2238201", "인천공항2터미널": "2238202",
    "서울남부": "0671801", "인천": "2224201", "광주(유·스퀘어)": "6193701", "대전복합": "3455101", "수원": "1658501",
    "성남": "1349701", "대구서부": "4248201", "천안": "3112001", "청주": "2839701",
}
TMONEY_ALIASES: dict[str, str] = {"광주": "광주(유·스퀘어)"}
TERMINAL_SUFFIXES = ("시외버스공용터미널", "시외버스터미널", "공용버스터미널", "종합버스터미널", "고속버스터미널",
                     "공용터미널", "종합터미널", "버스터미널", "터미널", "정류소")


class PostForm(TypedDict):
    action: str
    fields: dict[str, str]   # 화면에서 hidden input 으로 만들어 target=_blank 로 제출(UTF-8)
    opens: Opens             # 이 폼을 제출했을 때 열리는 화면


class BookingLink(TypedDict, total=False):
    provider: Provider
    label: str         # "코레일에서 조회"
    url: str
    prefilled: bool    # url 에 구간·날짜가 담겨 있음
    opens: Opens       # url 을 열면: LIST 목록이 바로 나옴 / FORM 조건만 채워짐('조회' 클릭 필요) / HOME 기본 페이지
    conditions: str    # "동대구 → 서울 · 2026-11-25(수) 07:30 이후 · 어른 1명" — 화면에 항상 함께 표시
    post_form: PostForm  # 있으면 화면은 url 대신 이 폼을 제출(KOBUS 한글 머리, 티머니 POST 전용). 채팅·캘린더는 url


def _station(name: str) -> str:
    """ODsay 역 이름('서울', '동대구역') → 예매 사이트 표기('서울', '동대구')."""
    name = name.strip()
    return name[:-1] if name.endswith("역") and len(name) > 1 else name


def _terminal(name: str) -> str:
    """ODsay 터미널 이름('동대구터미널', '동서울종합터미널') → 접미사 뗀 이름."""
    name = name.strip()
    for suffix in TERMINAL_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def _conditions(from_name: str, to_name: str, depart_at: datetime, adults: int) -> str:
    return f"{from_name} → {to_name} · {depart_at:%Y-%m-%d}({WEEKDAYS[depart_at.weekday()]}) {depart_at:%H:%M} 이후 · 어른 {adults}명"


def _link(provider: Provider, url: str, opens: Opens, conditions: str) -> BookingLink:
    return BookingLink(provider=provider, label=f"{NAME[provider]}에서 조회", url=url,
                       prefilled=opens != "HOME", opens=opens, conditions=conditions)


def build_korail_link(from_station: str, to_station: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """코레일 열차 목록. depart_at 이후 열차가 바로 나온다."""
    d = to_kst(depart_at)
    dep, arr = _station(from_station), _station(to_station)
    query = {"txtGoStart": dep, "txtGoEnd": arr, "txtGoAbrdDt": d.strftime("%Y%m%d"),
             "txtGoHour": d.strftime("%H%M00"), "txtPsgFlg_1": str(adults)}
    return _link("KORAIL", f"{KORAIL_LIST_URL}?{urlencode(query)}", "LIST", _conditions(dep, arr, d, adults))


def build_srt_link(from_station: str, to_station: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """SRT 조회 폼을 채워 연다. 시각은 2시간 단위로 내림(07:30 → '06시 이후'). 코드표에 없는 역이면 기본 페이지."""
    d = to_kst(depart_at)
    dep, arr = _station(from_station), _station(to_station)
    cond = _conditions(dep, arr, d, adults)
    dep_cd, arr_cd = SRT_STATION_CODES.get(dep), SRT_STATION_CODES.get(arr)
    if not (dep_cd and arr_cd):
        return _link("SRT", HOME["SRT"], "HOME", cond)
    query = {"pageId": "TK0101010000", "dptRsStnCd": dep_cd, "arvRsStnCd": arr_cd, "dptDt": d.strftime("%Y%m%d"),
             "dptTm": f"{d.hour // 2 * 2:02d}0000", "psgInfoPerPrnb1": str(adults),
             "stlbTrnClsfCd": "05", "trnGpCd": "109", "seatAttCd": "015", "isRequest": "Y"}
    return _link("SRT", f"{SRT_SEARCH_URL}?{urlencode(query)}", "FORM", cond)


def _kobus_code(name: str, other: str) -> str | None:
    key = _terminal(name)
    if key == SEOUL_EXPRESS:
        return "021" if KOBUS_ALIASES.get(_terminal(other)) in HONAM_KOBUS else "010"
    return KOBUS_ALIASES.get(key)


def build_kobus_link(from_terminal: str, to_terminal: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """KOBUS 배차 목록(그날 전체)을 바로 연다. 코드표에 없는 터미널이면 기본 페이지."""
    d = to_kst(depart_at)
    dep_cd, arr_cd = _kobus_code(from_terminal, to_terminal), _kobus_code(to_terminal, from_terminal)
    if not (dep_cd and arr_cd):
        return _link("KOBUS", HOME["KOBUS"], "HOME", _conditions(_terminal(from_terminal), _terminal(to_terminal), d, adults))
    dep, arr = KOBUS_TERMINALS[dep_cd], KOBUS_TERMINALS[arr_cd]
    query = {"deprCd": dep_cd, "arvlCd": arr_cd, "pathDvs": "sngl", "pathStep": "1", "pathStepRtn": "1",
             "crchDeprArvlYn": "N", "deprDtm": d.strftime("%Y%m%d"), "busClsCd": "0", "prmmDcYn": "N", "takeTime": "0"}
    display = {"deprNm": dep, "arvlNm": arr, "deprDtmAll": f"{d.year}. {d.month}. {d.day}. {WEEKDAYS[d.weekday()]}"}
    link = _link("KOBUS", f"{KOBUS_LIST_URL}?{urlencode(query)}", "LIST", _conditions(dep, arr, d, adults))
    link["post_form"] = PostForm(action=KOBUS_LIST_URL, fields={**query, **display}, opens="LIST")
    return link


def _tmoney_name(name: str) -> str:
    key = _terminal(name)
    return TMONEY_ALIASES.get(key, key)


def build_tmoney_link(from_terminal: str, to_terminal: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """티머니 시외버스. POST 전용이라 url 은 기본 페이지, post_form 이 배차 목록(정시 단위, 07:30 → 07:00 이후)을 연다.

    코드표에 없는 터미널이면 post_form 없이 기본 페이지.
    """
    d = to_kst(depart_at)
    dep, arr = _tmoney_name(from_terminal), _tmoney_name(to_terminal)
    link = _link("TMONEY_BUS", HOME["TMONEY_BUS"], "HOME", _conditions(dep, arr, d, adults))
    dep_cd, arr_cd = TMONEY_TERMINALS.get(dep), TMONEY_TERMINALS.get(arr)
    if dep_cd and arr_cd:
        fields = {"depr_Trml_Cd": dep_cd, "depr_Trml_Nm": dep, "arvl_Trml_Cd": arr_cd, "arvl_Trml_Nm": arr,
                  "depr_Dt": d.strftime("%Y-%m-%d"), "depr_Time": f"{d.hour:02d}:00",
                  "ig": str(adults), "im": "0", "ic": "0", "iv": "0", "bef_Aft_Dvs": "D", "req_Rec_Num": "10"}
        link["post_form"] = PostForm(action=TMONEY_LIST_URL, fields=fields, opens="LIST")
    return link


def build_booking_link(mode: str, from_name: str, to_name: str, depart_at: datetime | str,
                       train_type: str | None = None, adults: int = 1) -> BookingLink:
    """T1 후보·선택한 편 → 예약 링크. mode 는 odsay.Mode 값(TRAIN | EXPRESS_BUS | INTERCITY_BUS).

    열차는 표시 이름대로: SRT 면 SRT, 그 밖(KTX·ITX 등)은 코레일. KTX·SRT 통합으로 KTX 도 수서·동탄·평택지제를
    다니므로 역 이름으로 SRT 를 고르지 않는다 [변경 2026-11-19].
    """
    if mode == "TRAIN":
        srt = "SRT" in (train_type or "").upper()
        return (build_srt_link if srt else build_korail_link)(from_name, to_name, depart_at, adults)
    if mode == "EXPRESS_BUS":
        return build_kobus_link(from_name, to_name, depart_at, adults)
    if mode == "INTERCITY_BUS":
        return build_tmoney_link(from_name, to_name, depart_at, adults)
    raise ValueError(f"알 수 없는 수단입니다: {mode!r}")
