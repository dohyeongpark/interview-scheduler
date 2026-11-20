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

import re
from datetime import datetime
from typing import Literal, TypedDict
from urllib.parse import quote, urlencode

from app.agents.terminals import KOBUS_TERMINAL_PAIRS, TMONEY_TERMINAL_PAIRS
from app.agents.timeutil import to_kst

__all__ = ["BookingLink", "PostForm", "build_booking_link", "build_kobus_link", "build_korail_link", "build_srt_link",
           "build_tmoney_link", "build_citymap_link", "kobus_form", "tmoney_form"]

Provider = Literal["KORAIL", "SRT", "KOBUS", "TMONEY_BUS", "KAKAOMAP"]
Opens = Literal["LIST", "FORM", "HOME"]

WEEKDAYS = "월화수목금토일"
HOME: dict[str, str] = {
    "KORAIL": "https://www.korail.com/ticket/search/general",
    "SRT": "https://etk.srail.kr",
    "KOBUS": "https://www.kobus.co.kr/mrs/rotinf.do",
    "TMONEY_BUS": "https://txbus.t-money.co.kr",
    "KAKAOMAP": "https://map.kakao.com",
}
NAME: dict[str, str] = {"KORAIL": "코레일", "SRT": "SRT", "KOBUS": "고속버스 통합예매", "TMONEY_BUS": "시외버스 통합예매",
                        "KAKAOMAP": "카카오맵"}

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

SEOUL_EXPRESS = "서울"  # '서울고속버스터미널' 접미사 제거 결과
HONAM_KOBUS = {"500", "602"}  # 이쪽과 잇는 서울고속버스터미널은 호남선(센트럴시티) [가정]

# 터미널 코드표(전체)는 terminals.py — 각 예매 사이트 '출발지 선택' 공개 화면에서 2026-11-19 뽑음.
# 코드 → 화면에 보이는 이름(같은 코드의 첫 이름). 표에 없는 터미널은 예매 첫 화면으로 간다
KOBUS_TERMINALS: dict[str, str] = {}
for _c, _n in KOBUS_TERMINAL_PAIRS:
    KOBUS_TERMINALS.setdefault(_c, _n)
TMONEY_TERMINALS: dict[str, str] = {}   # 티머니: 코드 → 이름
for _c, _n in TMONEY_TERMINAL_PAIRS:
    TMONEY_TERMINALS.setdefault(_c, _n)
TERMINAL_SUFFIXES = ("시외버스공용터미널", "시외버스터미널", "공용버스터미널", "종합버스터미널", "고속버스터미널",
                     "공용터미널", "종합터미널", "버스터미널", "터미널", "정류소")


def _strip_paren(name: str) -> str:
    return re.sub(r"\([^)]*\)", "", name).strip()


def _build_aliases(pairs: tuple[tuple[str, str], ...], drop_suffixes: tuple[str, ...] = ()) -> dict[str, str]:
    """사이트 이름 → 코드. 이름 그대로 + 괄호·접미사를 뗀 이름(그 이름을 쓰는 터미널이 하나뿐일 때만).
    같은 이름이 서로 다른 코드에 있으면(예: 진주) 어느 쪽인지 몰라 넣지 않는다 → 예매 첫 화면."""
    by_name: dict[str, set[str]] = {}
    for code, name in pairs:
        by_name.setdefault(name, set()).add(code)
    stems: dict[str, set[str]] = {}
    for code, name in pairs:
        for stem in {_strip_paren(name), *(name[: -len(x)] for x in drop_suffixes if name.endswith(x) and len(name) > len(x))}:
            if stem and stem != name:
                stems.setdefault(stem, set()).add(code)
    out = {n: next(iter(cs)) for n, cs in by_name.items() if len(cs) == 1}
    for stem, cs in stems.items():
        if stem not in by_name and len(cs) == 1:
            out.setdefault(stem, next(iter(cs)))
    return out


# 직접 확인한 별칭이 우선 (표의 이름과 ODsay 이름이 다른 곳)
KOBUS_ALIASES: dict[str, str] = {**_build_aliases(KOBUS_TERMINAL_PAIRS, ("고속터미널",)),
                                 "센트럴시티": "021", "광주": "500", "성남": "120", "서울경부": "010"}
_TMONEY_BY_NAME = _build_aliases(TMONEY_TERMINAL_PAIRS)
TMONEY_ALIASES: dict[str, str] = {**_TMONEY_BY_NAME, "광주": "6193701"}


def _candidates(raw: str) -> list[str]:
    """ODsay 터미널 이름 → 사이트 이름 후보 (긴 것부터). '경주시외버스터미널' → 경주시외 → 경주"""
    raw = raw.strip()
    out = {raw}
    for suffix in TERMINAL_SUFFIXES:
        if raw.endswith(suffix) and len(raw) > len(suffix):
            out.add(raw[: -len(suffix)])
    return sorted(out, key=len, reverse=True)


def _find_code(raw: str, aliases: dict[str, str]) -> str | None:
    for cand in _candidates(raw):
        if cand in aliases:
            return aliases[cand]
    return None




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
    post_form: PostForm  # 있으면 이 폼을 POST 로 제출해야 조건이 다 채워진다(KOBUS 한글 머리, 티머니 POST 전용)
    go: str            # post_form 이 있을 때 서버 중간 페이지 경로(/go/…). 열면 서버가 폼을 자동 제출 — 화면·답변 속 링크는 이것을 쓴다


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
    if SEOUL_EXPRESS in _candidates(name):
        o = _find_code(other, KOBUS_ALIASES)
        return "021" if o in HONAM_KOBUS else "010"
    return _find_code(name, KOBUS_ALIASES)


def kobus_form(dep_cd: str, arr_cd: str, yyyymmdd: str) -> PostForm | None:
    """KOBUS 배차 목록 POST 폼 (UTF-8 한글 표시값 포함). 코드·날짜가 맞지 않으면 None — /go/kobus 가 검증에도 쓴다."""
    if dep_cd not in KOBUS_TERMINALS or arr_cd not in KOBUS_TERMINALS or dep_cd == arr_cd:
        return None
    try:
        d = datetime.strptime(yyyymmdd, "%Y%m%d")
    except ValueError:
        return None
    fields = {"deprCd": dep_cd, "arvlCd": arr_cd, "pathDvs": "sngl", "pathStep": "1", "pathStepRtn": "1",
              "crchDeprArvlYn": "N", "deprDtm": yyyymmdd, "busClsCd": "0", "prmmDcYn": "N", "takeTime": "0",
              "deprNm": KOBUS_TERMINALS[dep_cd], "arvlNm": KOBUS_TERMINALS[arr_cd],
              "deprDtmAll": f"{d.year}. {d.month}. {d.day}. {WEEKDAYS[d.weekday()]}"}
    return PostForm(action=KOBUS_LIST_URL, fields=fields, opens="LIST")


def build_kobus_link(from_terminal: str, to_terminal: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """KOBUS 배차 목록(그날 전체, 시각 필터 없음)을 연다. GET 은 한글 표시값이 깨져 화면 머리가 비므로
    post_form 과 서버 중간 페이지(go)를 함께 준다. 코드표에 없는 터미널이면 기본 페이지."""
    d = to_kst(depart_at)
    dep_cd, arr_cd = _kobus_code(from_terminal, to_terminal), _kobus_code(to_terminal, from_terminal)
    if not (dep_cd and arr_cd):
        return _link("KOBUS", HOME["KOBUS"], "HOME", _conditions(_terminal(from_terminal), _terminal(to_terminal), d, adults))
    date = d.strftime("%Y%m%d")
    form = kobus_form(dep_cd, arr_cd, date)
    dep, arr = KOBUS_TERMINALS[dep_cd], KOBUS_TERMINALS[arr_cd]
    query = {k: form["fields"][k] for k in ("deprCd", "arvlCd", "pathDvs", "pathStep", "pathStepRtn", "crchDeprArvlYn",
                                           "deprDtm", "busClsCd", "prmmDcYn", "takeTime")}
    link = _link("KOBUS", f"{KOBUS_LIST_URL}?{urlencode(query)}", "LIST", _conditions(dep, arr, d, adults))
    link["post_form"] = form
    link["go"] = f"/go/kobus?{urlencode({'dep': dep_cd, 'arr': arr_cd, 'date': date})}"
    return link


def tmoney_form(dep_cd: str, arr_cd: str, date_iso: str, hhmm: str, adults: int = 1) -> PostForm | None:
    """티머니 배차 목록 POST 폼. 코드·날짜·시각이 맞지 않으면 None."""
    if dep_cd not in TMONEY_TERMINALS or arr_cd not in TMONEY_TERMINALS or dep_cd == arr_cd or not 1 <= adults <= 9:
        return None
    try:
        datetime.strptime(date_iso, "%Y-%m-%d")
        datetime.strptime(hhmm, "%H:%M")
    except ValueError:
        return None
    fields = {"depr_Trml_Cd": dep_cd, "depr_Trml_Nm": TMONEY_TERMINALS[dep_cd], "arvl_Trml_Cd": arr_cd,
              "arvl_Trml_Nm": TMONEY_TERMINALS[arr_cd], "depr_Dt": date_iso, "depr_Time": hhmm,
              "ig": str(adults), "im": "0", "ic": "0", "iv": "0", "bef_Aft_Dvs": "D", "req_Rec_Num": "10"}
    return PostForm(action=TMONEY_LIST_URL, fields=fields, opens="LIST")


def build_tmoney_link(from_terminal: str, to_terminal: str, depart_at: datetime | str, adults: int = 1) -> BookingLink:
    """티머니 시외버스. POST 전용(GET 405)이라 url 은 기본 페이지, post_form·go 가 배차 목록(정시 단위, 07:30 → 07:00 이후)을 연다.

    코드표에 없는 터미널이면 post_form 없이 기본 페이지.
    """
    d = to_kst(depart_at)
    dep_cd, arr_cd = _find_code(from_terminal, TMONEY_ALIASES), _find_code(to_terminal, TMONEY_ALIASES)
    if not (dep_cd and arr_cd):
        return _link("TMONEY_BUS", HOME["TMONEY_BUS"], "HOME",
                     _conditions(_terminal(from_terminal), _terminal(to_terminal), d, adults))
    hhmm = f"{d.hour:02d}:00"
    date = d.strftime("%Y-%m-%d")
    form = tmoney_form(dep_cd, arr_cd, date, hhmm, adults)
    link = _link("TMONEY_BUS", HOME["TMONEY_BUS"], "HOME",
                 _conditions(TMONEY_TERMINALS[dep_cd], TMONEY_TERMINALS[arr_cd], d, adults))
    if form:
        link["post_form"] = form
        link["go"] = "/go/tmoney?" + urlencode({"dep": dep_cd, "arr": arr_cd, "date": date, "time": hhmm, "adults": adults})
    return link


def build_citymap_link(home: dict, venue: dict, depart_at: datetime | str, from_name: str = "집", to_name: str = "면접장") -> BookingLink:
    """같은 도시 안 이동: 카카오맵 대중교통 길찾기(link/by/traffic — publictransit 은 인식 못 해 자동차로 열림, 2026-11-20 확인). 시간표가 없어 실제 배차는 거기서 확인."""
    d = to_kst(depart_at)

    def part(name: str, p: dict) -> str:
        return f"{quote(name, safe='')},{p['lat']},{p['lng']}"
    url = f"{HOME['KAKAOMAP']}/link/by/traffic/{part(from_name, home)}/{part(to_name, venue)}"
    link = _link("KAKAOMAP", url, "LIST", f"{from_name} → {to_name} · {d:%Y-%m-%d}({WEEKDAYS[d.weekday()]}) {d:%H:%M} 출발 기준 · 대중교통")
    link["label"] = "카카오맵에서 길찾기"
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
