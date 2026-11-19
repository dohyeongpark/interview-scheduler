from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from app.agents.links import (build_booking_link, build_kobus_link, build_korail_link, build_srt_link,
                              build_tmoney_link)


def k(s: str) -> datetime:
    return datetime.fromisoformat(s + "+09:00")


def query(url: str) -> dict[str, str]:
    return {key: v[0] for key, v in parse_qs(urlsplit(url).query).items()}


# ---- 코레일 ----

def test_korail_link_prefills_route_date_and_time():
    link = build_korail_link("동대구", "서울", k("2026-11-25T07:30"))
    assert (link["provider"], link["prefilled"], link["opens"]) == ("KORAIL", True, "LIST")
    assert link["url"].startswith("https://www.korail.com/ticket/search/list?")
    assert query(link["url"]) == {
        "txtGoStart": "동대구", "txtGoEnd": "서울",
        "txtGoAbrdDt": "20261125", "txtGoHour": "073000", "txtPsgFlg_1": "1",
    }
    assert link["conditions"] == "동대구 → 서울 · 2026-11-25(수) 07:30 이후 · 어른 1명"


def test_korail_link_strips_station_suffix_and_accepts_iso_string():
    link = build_korail_link("동대구역 ", "서울역", "2026-11-25T18:05:00+09:00", adults=2)
    q = query(link["url"])
    assert (q["txtGoStart"], q["txtGoEnd"], q["txtGoHour"], q["txtPsgFlg_1"]) == ("동대구", "서울", "180500", "2")


def test_korail_link_converts_to_kst():
    q = query(build_korail_link("서울", "부산", "2026-11-24T23:10:00+00:00")["url"])
    assert (q["txtGoAbrdDt"], q["txtGoHour"]) == ("20261125", "081000")


# ---- SRT ----

def test_srt_link_fills_form_with_codes_and_two_hour_slot():
    link = build_srt_link("동대구", "수서역", k("2026-11-25T07:30"))
    assert (link["provider"], link["prefilled"], link["opens"]) == ("SRT", True, "FORM")
    assert link["url"].startswith("https://etk.srail.kr/hpg/hra/01/selectScheduleList.do?")
    q = query(link["url"])
    assert (q["dptRsStnCd"], q["arvRsStnCd"], q["dptDt"], q["dptTm"], q["psgInfoPerPrnb1"]) == \
        ("0015", "0551", "20261125", "060000", "1")
    assert link["conditions"] == "동대구 → 수서 · 2026-11-25(수) 07:30 이후 · 어른 1명"


@pytest.mark.parametrize(("hhmm", "slot"), [("00:10", "000000"), ("05:59", "040000"), ("06:00", "060000"),
                                            ("23:50", "220000")])
def test_srt_time_slot(hhmm, slot):
    assert query(build_srt_link("수서", "부산", k(f"2026-11-25T{hhmm}"))["url"])["dptTm"] == slot


def test_srt_unknown_station_falls_back_to_home():
    link = build_srt_link("수서", "강릉", k("2026-11-25T07:30"))
    assert (link["url"], link["prefilled"], link["opens"]) == ("https://etk.srail.kr", False, "HOME")
    assert link["conditions"].startswith("수서 → 강릉")


# ---- KOBUS ----

def test_kobus_link_opens_list_with_header_values():
    link = build_kobus_link("동대구터미널", "서울고속버스터미널", k("2026-11-25T07:30"))
    assert (link["provider"], link["prefilled"], link["opens"]) == ("KOBUS", True, "LIST")
    assert link["url"].startswith("https://www.kobus.co.kr/mrs/alcnSrch.do?")
    q = query(link["url"])
    assert (q["deprCd"], q["arvlCd"], q["deprDtm"], q["pathDvs"], q["busClsCd"]) == ("801", "010", "20261125", "sngl", "0")
    assert not {"deprNm", "arvlNm", "deprDtmAll"} & q.keys()   # GET 쿼리의 한글은 서버에서 깨짐
    form = link["post_form"]
    assert form["action"] == "https://www.kobus.co.kr/mrs/alcnSrch.do"
    assert form["fields"] == {**q, "deprNm": "동대구", "arvlNm": "서울경부", "deprDtmAll": "2026. 11. 25. 수"}
    assert form["opens"] == "LIST"
    assert link["conditions"] == "동대구 → 서울경부 · 2026-11-25(수) 07:30 이후 · 어른 1명"


def test_kobus_date_display_has_no_zero_padding():
    f = build_kobus_link("동서울종합터미널", "부산종합버스터미널", k("2026-12-05T09:00"))["post_form"]["fields"]
    assert (f["deprCd"], f["arvlCd"], f["deprDtmAll"]) == ("032", "700", "2026. 12. 5. 토")


@pytest.mark.parametrize(("other", "seoul_code"), [("광주종합버스터미널", "021"), ("전주고속버스터미널", "021"),
                                                   ("동대구터미널", "010"), ("대전복합터미널", "010")])
def test_kobus_seoul_express_splits_gyeongbu_and_honam(other, seoul_code):
    q = query(build_kobus_link("서울고속버스터미널", other, k("2026-11-25T07:30"))["url"])
    assert q["deprCd"] == seoul_code
    q = query(build_kobus_link(other, "서울고속버스터미널", k("2026-11-25T07:30"))["url"])
    assert q["arvlCd"] == seoul_code


def test_kobus_unknown_terminal_falls_back_to_home():
    link = build_kobus_link("없는고속버스터미널", "동서울종합터미널", k("2026-11-25T07:30"))
    assert (link["url"], link["prefilled"], link["opens"]) == ("https://www.kobus.co.kr/mrs/rotinf.do", False, "HOME")
    assert "post_form" not in link and "go" not in link
    assert link["conditions"].startswith("없는 → 동서울")


# ---- 티머니 시외버스 ----

def test_tmoney_post_form_opens_list_and_url_is_home():
    link = build_tmoney_link("동서울종합터미널", "원주시외버스터미널", k("2026-11-25T09:40"))
    assert (link["provider"], link["url"], link["prefilled"], link["opens"]) ==         ("TMONEY_BUS", "https://txbus.t-money.co.kr", False, "HOME")   # GET 405 라 링크는 기본 페이지
    form = link["post_form"]
    assert (form["action"], form["opens"]) == ("https://txbus.t-money.co.kr/otck/readAlcnList.do", "LIST")
    assert form["fields"] == {
        "depr_Trml_Cd": "0511601", "depr_Trml_Nm": "동서울", "arvl_Trml_Cd": "2638201", "arvl_Trml_Nm": "원주",
        "depr_Dt": "2026-11-25", "depr_Time": "09:00", "ig": "1", "im": "0", "ic": "0", "iv": "0",
        "bef_Aft_Dvs": "D", "req_Rec_Num": "10",
    }
    assert link["conditions"] == "동서울 → 원주 · 2026-11-25(수) 09:40 이후 · 어른 1명"


def test_tmoney_aliases_and_adults():
    f = build_tmoney_link("서울남부터미널", "광주종합버스터미널", k("2026-11-25T18:05"), adults=2)["post_form"]["fields"]
    assert (f["depr_Trml_Cd"], f["arvl_Trml_Cd"], f["arvl_Trml_Nm"], f["depr_Time"], f["ig"]) ==         ("0671801", "6193701", "광주(유·스퀘어)", "18:00", "2")


def test_tmoney_unknown_terminal_has_no_post_form():
    link = build_tmoney_link("없는시외버스터미널", "서울남부터미널", k("2026-11-25T07:30"))
    assert "post_form" not in link and "go" not in link and link["opens"] == "HOME"
    assert link["conditions"].startswith("없는 → 서울남부")


# ---- 수단별 분기 ----

def test_train_goes_to_korail():
    link = build_booking_link("TRAIN", "동대구", "영등포", k("2026-11-25T06:00"), train_type="ITX")
    assert (link["provider"], link["opens"]) == ("KORAIL", "LIST")


@pytest.mark.parametrize(("frm", "to", "train_type"), [("부산", "서울", "SRT"), ("동대구", "수서", "SRT")])
def test_srt_routes_go_to_srt(frm, to, train_type):
    link = build_booking_link("TRAIN", frm, to, k("2026-11-25T07:30"), train_type=train_type)
    assert (link["provider"], link["opens"]) == ("SRT", "FORM")


@pytest.mark.parametrize("train_type", ["KTX", "KTX-산천", None])
def test_ktx_to_suseo_goes_to_korail(train_type):
    """KTX·SRT 통합으로 KTX 도 수서를 다님 → 역이 아니라 표시 이름으로 고른다 [변경 2026-11-19]."""
    link = build_booking_link("TRAIN", "동대구", "수서", k("2026-11-25T07:30"), train_type=train_type)
    assert (link["provider"], link["opens"]) == ("KORAIL", "LIST")
    assert query(link["url"])["txtGoEnd"] == "수서"


def test_express_bus_goes_to_kobus():
    link = build_booking_link("EXPRESS_BUS", "동대구터미널", "서울고속버스터미널", k("2026-11-25T07:30"))
    assert (link["provider"], link["opens"]) == ("KOBUS", "LIST")


def test_intercity_bus_goes_to_tmoney():
    link = build_booking_link("INTERCITY_BUS", "동서울종합터미널", "원주시외버스터미널", k("2026-11-25T07:30"))
    assert (link["provider"], link["post_form"]["opens"]) == ("TMONEY_BUS", "LIST")


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        build_booking_link("AIR", "대구", "김포", k("2026-11-25T07:30"))


# ---- 터미널 코드표 확장·서버 중간 페이지 경로 [2026-11-19] ----

def test_kobus_full_table_matches_odsay_names():
    """서대구(805)처럼 이전 표에 없던 터미널도 조건이 채워진다."""
    link = build_kobus_link("서대구고속버스터미널", "서울고속버스터미널", k("2026-11-24T07:00"))
    assert (link["opens"], link["post_form"]["fields"]["deprCd"], link["post_form"]["fields"]["deprNm"]) == ("LIST", "805", "서대구")
    assert link["go"] == "/go/kobus?dep=805&arr=010&date=20261124"
    assert link["conditions"] == "서대구 → 서울경부 · 2026-11-24(화) 07:00 이후 · 어른 1명"


def test_kobus_go_path_and_url_only_for_known_terminals():
    link = build_kobus_link("동대구터미널", "서울고속버스터미널", k("2026-11-24T07:00"))
    assert link["go"] == "/go/kobus?dep=801&arr=010&date=20261124"
    assert query(link["url"])["deprCd"] == "801"      # 직접 GET 은 캘린더 등 다른 곳용으로 남김


def test_tmoney_full_table_and_go_path():
    link = build_tmoney_link("경주시외버스터미널", "서울남부터미널", k("2026-11-24T07:30"))
    assert link["post_form"]["fields"]["depr_Trml_Cd"] == "3815701"          # 경주시외 (경주고속 3815702 와 구분)
    assert link["go"] == "/go/tmoney?dep=3815701&arr=0671801&date=2026-11-24&time=07%3A00&adults=1"


def test_tmoney_ambiguous_name_falls_back_to_home():
    """같은 이름이 서로 다른 코드에 있으면(진주) 틀린 곳으로 보내지 않고 첫 화면으로."""
    link = build_tmoney_link("진주시외버스터미널", "서울남부터미널", k("2026-11-24T07:30"))
    assert link["opens"] == "HOME" and "go" not in link and "post_form" not in link


def test_form_builders_validate_codes_and_dates():
    from app.agents.links import kobus_form, tmoney_form
    assert kobus_form("801", "010", "20261124")["fields"]["deprNm"] == "동대구"
    assert kobus_form("801", "801", "20261124") is None                      # 같은 터미널
    assert kobus_form("999", "010", "20261124") is None                      # 모르는 코드
    assert kobus_form("801", "010", "20261340") is None                      # 없는 날짜
    assert kobus_form("<x>", "010", "20261124") is None
    assert tmoney_form("0511601", "2638201", "2026-11-24", "07:00")["fields"]["depr_Time"] == "07:00"
    assert tmoney_form("0511601", "2638201", "2026-11-24", "25:00") is None
    assert tmoney_form("0511601", "0511601", "2026-11-24", "07:00") is None
    assert tmoney_form("0511601", "2638201", "2026-11-24", "07:00", adults=0) is None


def test_terminal_tables_are_well_formed():
    from app.agents.links import KOBUS_TERMINALS, TMONEY_TERMINALS
    assert all(len(c) == 3 and c.isdigit() for c in KOBUS_TERMINALS) and len(KOBUS_TERMINALS) > 200
    assert all(len(c) == 7 and c.isdigit() for c in TMONEY_TERMINALS) and len(TMONEY_TERMINALS) > 300
    assert (KOBUS_TERMINALS["801"], KOBUS_TERMINALS["805"], KOBUS_TERMINALS["010"]) == ("동대구", "서대구", "서울경부")
