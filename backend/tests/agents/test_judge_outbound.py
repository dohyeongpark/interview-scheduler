"""가는 편 판정 (SPEC §5.2) — 손으로 만든 경우 + 녹화한 S1~S3 시간표."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.agents.judge_rules import (Buffers, CityLeg, Constraints, Service, Violation, check_outbound,
                                    choose_outbound, summarize)


def k(hhmm: str, day: str = "2026-11-24") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00+09:00")


def svc(dep: str, arr: str, fare: int | None = 37500, no: str = "1") -> Service:
    return Service(service_no=no, service_type="KTX", depart_at=k(dep), arrive_at=k(arr), fare_krw=fare)


ACCESS = CityLeg(duration_min=14, rides=1, fare_krw=1500)   # 집 → 역 (지하철 1회)
EGRESS = CityLeg(duration_min=27, rides=2, fare_krw=1650)   # 역 → 면접장 (지하철 2회)
START = k("14:00")


# ---- 계산식 ----

def test_formula():
    chk = check_outbound(svc("10:20", "12:03"), ACCESS, EGRESS, START)
    assert chk.deadline == k("13:15")                 # 14:00 − 45분
    assert chk.venue_arrive_at == k("12:40")          # 12:03 + 10 + 27
    assert chk.home_depart_at == k("09:56")           # 10:20 − 10 − 14
    assert chk.slack_min == 35
    assert chk.transfers == 3                         # 탄 횟수 4 (지하철·KTX·지하철·지하철) − 1
    assert chk.ok and chk.reasons == []


def test_exactly_on_deadline_is_ok():
    assert check_outbound(svc("10:55", "12:38"), ACCESS, EGRESS, START).ok  # 12:38+37 = 13:15


def test_custom_buffers():
    chk = check_outbound(svc("10:20", "12:03"), ACCESS, EGRESS, START, Buffers(arrival_min=60, transfer_min=5))
    assert chk.deadline == k("13:00")
    assert chk.venue_arrive_at == k("12:35")
    assert chk.home_depart_at == k("10:01")


def test_violations_with_reasons():
    c = Constraints(earliest_departure=k("10:00"), max_transfers=2)
    chk = check_outbound(svc("10:59", "12:42"), ACCESS, EGRESS, START, constraints=c)
    assert chk.violations == [Violation.LATE, Violation.TOO_MANY_TRANSFERS]
    assert "4분 늦음" in chk.reasons[0] and "상한 2회" in chk.reasons[1]  # 12:42 + 10 + 27 = 13:19

    chk = check_outbound(svc("10:20", "12:03"), ACCESS, EGRESS, START, constraints=c)
    assert chk.violations == [Violation.TOO_EARLY, Violation.TOO_MANY_TRANSFERS]
    assert "4분 이름" in chk.reasons[0]  # 집 09:56 < 10:00


def test_walk_only_legs_have_no_rides():
    walk = CityLeg.from_tool({"duration_min": 5, "legs": [{"mode": "WALK", "duration_min": 5}], "fare_krw": 0})
    assert walk.rides == 0
    assert check_outbound(svc("10:20", "12:03"), walk, walk, START).transfers == 0


# ---- 선택 ----

def test_recommends_last_ok_with_neighbors():
    services = [svc("09:30", "11:13", no="a"), svc("10:01", "11:44", no="b"), svc("10:20", "12:03", no="c"),
                svc("10:59", "12:42", no="d"), svc("11:30", "13:13", no="e")]
    ch = choose_outbound(services, ACCESS, EGRESS, START)
    assert (ch.satisfied, ch.checked) == (3, 5)
    assert ch.recommended.service.service_no == "c"   # 도착 기준을 지키는 마지막 편
    assert ch.earlier.service.service_no == "b"
    assert ch.later.service.service_no == "d" and not ch.later.ok
    assert [k.service.service_no for k in ch.ranked] == ["c", "b", "d"]
    assert ch.needs_earlier_departure is None and ch.fastest_allowed is None


def test_single_ok_has_no_earlier():
    ch = choose_outbound([svc("10:20", "12:03", no="only"), svc("10:59", "12:42", no="late")], ACCESS, EGRESS, START)
    assert ch.recommended.service.service_no == "only" and ch.earlier is None
    assert [k.service.service_no for k in ch.ranked] == ["only", "late"]


def test_last_service_ok_has_no_later():
    ch = choose_outbound([svc("10:01", "11:44", no="a"), svc("10:20", "12:03", no="b")], ACCESS, EGRESS, START)
    assert (ch.recommended.service.service_no, ch.earlier.service.service_no) == ("b", "a")
    assert ch.later is None


def bus(dep: str, cls: str, fare: int | None) -> Service:
    """고속버스 한 편 (소요 190분)."""
    return Service(service_type=cls, seat_class=cls, depart_at=k(dep), arrive_at=k(dep) + timedelta(minutes=190),
                   fare_krw=fare)


def test_same_departure_bus_class_order():
    # 우등 > 프리미엄 > 일반, 심야 우등 = 우등
    services = [bus("08:00", "일반", 20300), bus("08:00", "프리미엄", 39000), bus("08:00", "우등", 30000),
                bus("08:30", "일반", 20300), bus("08:30", "심야 우등", 36000)]
    ch = choose_outbound(services, ACCESS, EGRESS, START)
    assert ch.recommended.service.seat_class == "심야 우등" and ch.recommended.service.depart_at == k("08:30")
    assert ch.earlier.service.seat_class == "우등" and ch.earlier.service.depart_at == k("08:00")
    assert ch.checked == 5 and ch.satisfied == 2  # 출발 시각 2개


def test_same_departure_train_class_order():
    def train(cls: str, no: str) -> Service:
        return Service(service_no=no, service_type=cls, depart_at=k("10:20"), arrive_at=k("12:03"), fare_krw=20000)

    services = [train("무궁화", "m"), train("ITX-새마을", "i"), train("새마을", "s"), train("SRT", "srt")]
    assert choose_outbound(services, ACCESS, EGRESS, START).recommended.service.service_no == "srt"
    assert choose_outbound(services[:3], ACCESS, EGRESS, START).recommended.service.service_no == "i"  # ITX > 새마을
    assert choose_outbound([services[0], services[2]], ACCESS, EGRESS, START).recommended.service.service_no == "s"


def test_prefer_cheap_on_same_departure():
    services = [bus("08:00", "우등", 30000), bus("08:00", "일반", 20300), bus("08:00", "프리미엄", None)]
    assert choose_outbound(services, ACCESS, EGRESS, START).recommended.service.seat_class == "우등"
    cheap = choose_outbound(services, ACCESS, EGRESS, START, constraints=Constraints(prefer_cheap=True))
    assert cheap.recommended.service.seat_class == "일반"


def test_unknown_fare_after_known_within_same_class():
    services = [bus("08:00", "우등", None), bus("08:00", "우등", 30000)]
    assert choose_outbound(services, ACCESS, EGRESS, START).recommended.service.fare_krw == 30000


def test_no_services():
    ch = choose_outbound([], ACCESS, EGRESS, START)
    assert ch.recommended is None and ch.checked == 0 and ch.fastest_allowed is None


def test_summarize():
    s = summarize(check_outbound(svc("10:20", "12:03", no="392"), ACCESS, EGRESS, START))
    assert s["service"] == "KTX 392 10:20발"
    assert s["home_depart_at"] == "2026-11-24T09:56:00+09:00"
    assert summarize(None) is None


# ---- 녹화 데이터: S1~S3 (동대구 → 수서 KTX, 2026-11-24 화) ----

def test_s1_recorded(s1):
    r = s1.train
    assert (r.from_name, r.to_name) == ("동대구", "수서")
    ch = choose_outbound(r.outbound, r.access, r.egress, k("14:00"))
    assert (ch.satisfied, ch.checked) == (11, 42)
    rec = ch.recommended
    assert rec.service.label() == "KTX 392 10:20발"
    assert (rec.home_depart_at, rec.venue_arrive_at) == (k("09:56"), k("12:40"))
    assert ch.earlier.service.label() == "KTX 318 10:01발"
    assert ch.later.service.label() == "KTX 320 10:59발" and ch.later.slack_min == -5


def test_s1_recorded_bus(s1):
    r = next(x for x in s1.routes if x.from_name == "서대구고속버스터미널")
    ch = choose_outbound(r.outbound, r.access, r.egress, k("14:00"))
    assert (ch.recommended.service.label(), ch.earlier.service.label()) == ("우등 09:30발", "우등 09:00발")
    assert ch.recommended.slack_min == 9


def test_s2_recorded_suggests_earlier_departure(s1):
    r = s1.train
    ch = choose_outbound(r.outbound, r.access, r.egress, k("09:00"),
                         constraints=Constraints(earliest_departure=k("07:30")))
    assert ch.recommended is None and ch.satisfied == 0
    assert ch.needs_earlier_departure.home_depart_at == k("05:24")   # "출발을 05:24로 당기면 가능"
    assert ch.needs_earlier_departure.service.label() == "KTX 302 05:48발"
    assert ch.fastest_allowed.venue_arrive_at == k("10:40")          # 07:30 이후 출발 최단 도착
    assert ch.fastest_allowed.slack_min == -145


def test_s3_recorded_no_same_day_option(s1):
    r = s1.train
    ch = choose_outbound(r.outbound, r.access, r.egress, k("08:00"),
                         constraints=Constraints(earliest_departure=k("08:00")))
    assert ch.recommended is None
    assert ch.needs_earlier_departure is None        # 첫차로도 07:15 도착 불가
    assert ch.fastest_allowed.venue_arrive_at == k("10:54")


@pytest.mark.parametrize("start", ["09:00", "08:00"])
def test_s2_s3_no_route_satisfies(s1, start):
    earliest = "07:30" if start == "09:00" else "08:00"
    for r in s1.routes:  # 열차 2쌍 + 고속버스 2쌍 모두 불충족 → 재계획 대상
        ch = choose_outbound(r.outbound, r.access, r.egress, k(start),
                             constraints=Constraints(earliest_departure=k(earliest)))
        assert ch.recommended is None, (r.mode, r.from_name)
