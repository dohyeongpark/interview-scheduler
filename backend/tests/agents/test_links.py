from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from app.agents.links import build_booking_link, build_korail_link


def k(s: str) -> datetime:
    return datetime.fromisoformat(s + "+09:00")


def query(url: str) -> dict[str, str]:
    return {key: v[0] for key, v in parse_qs(urlsplit(url).query).items()}


def test_korail_link_prefills_route_date_and_time():
    link = build_korail_link("동대구", "서울", k("2026-11-25T07:30"))
    assert link["provider"] == "KORAIL"
    assert link["prefilled"] is True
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


def test_train_goes_to_korail():
    link = build_booking_link("TRAIN", "동대구", "영등포", k("2026-11-25T06:00"), train_type="ITX")
    assert link["provider"] == "KORAIL" and link["prefilled"] is True


@pytest.mark.parametrize(("frm", "to", "train_type"), [
    ("동대구", "수서", "KTX"),      # ODsay 가 SRT 구간을 KTX 로 줄 때도 있음
    ("부산", "서울", "SRT"),
])
def test_srt_falls_back_to_home_page_with_conditions(frm, to, train_type):
    link = build_booking_link("TRAIN", frm, to, k("2026-11-25T07:30"), train_type=train_type)
    assert link["provider"] == "SRT"
    assert link["prefilled"] is False
    assert link["url"] == "https://etk.srail.kr"
    assert link["conditions"].startswith(f"{frm} → {to} · 2026-11-25(수) 07:30")


@pytest.mark.parametrize(("mode", "provider"), [("EXPRESS_BUS", "KOBUS"), ("INTERCITY_BUS", "TMONEY_BUS")])
def test_bus_falls_back_to_home_page(mode, provider):
    link = build_booking_link(mode, "동대구", "서울경부", k("2026-11-25T07:30"))
    assert link["provider"] == provider and link["prefilled"] is False
    assert "동대구 → 서울경부" in link["conditions"]


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        build_booking_link("AIR", "대구", "김포", k("2026-11-25T07:30"))
