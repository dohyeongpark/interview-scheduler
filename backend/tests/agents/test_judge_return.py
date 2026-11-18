"""귀가편 선택, 왕복 비용, 요금 없는 구간 (SPEC §5.2)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.agents.judge_rules import (CityLeg, ReturnStatus, Service, choose_outbound, choose_return,
                                    representative_fare, round_trip_cost)


def k(hhmm: str, day: str = "2026-11-24") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00+09:00")


def svc(dep: str, minutes: int = 103, fare: int | None = 37500, cls: str = "KTX", no: str = "1") -> Service:
    return Service(service_no=no, service_type=cls, seat_class=cls, depart_at=k(dep),
                   arrive_at=k(dep) + timedelta(minutes=minutes), fare_krw=fare)


BACK_ACCESS = CityLeg(duration_min=27, rides=2, fare_krw=1550)   # 면접장 → 역
BACK_EGRESS = CityLeg(duration_min=14, rides=1, fare_krw=1500)   # 역 → 집
ACCESS = CityLeg(duration_min=14, rides=1, fare_krw=1500)
EGRESS = CityLeg(duration_min=27, rides=2, fare_krw=1550)


# ---- 귀가편 ----

def test_first_service_after_ready_time():
    inbound = [svc("15:30", no="a"), svc("15:37", no="b"), svc("15:51", no="c"), svc("16:21", no="d")]
    ret = choose_return(inbound, BACK_ACCESS, BACK_EGRESS, k("15:00"))
    assert ret.status is ReturnStatus.SELECTED
    assert ret.ready_at == k("15:37")                        # 15:00 + 27 + 10
    assert ret.recommended.service.service_no == "b"         # 15:37 정각 출발도 탈 수 있음
    assert ret.recommended.wait_min == 0
    assert ret.recommended.home_arrive_at == k("17:44")      # 15:37 + 103 + 10 + 14
    assert ret.later.service.service_no == "c"
    assert ret.fare_krw == 37500 and ret.fare_basis == "선택한 귀가편 요금"


def test_same_departure_uses_class_order_and_prefer_cheap():
    inbound = [svc("16:00", 190, 20300, "일반"), svc("16:00", 190, 39000, "프리미엄"), svc("16:00", 190, 30000, "우등")]
    assert choose_return(inbound, BACK_ACCESS, BACK_EGRESS, k("15:00")).recommended.service.seat_class == "우등"
    cheap = choose_return(inbound, BACK_ACCESS, BACK_EGRESS, k("15:00"), prefer_cheap=True)
    assert cheap.recommended.service.seat_class == "일반" and cheap.fare_krw == 20300


def test_no_service_after_interview():
    ret = choose_return([svc("15:00"), svc("21:00")], BACK_ACCESS, BACK_EGRESS, k("21:00"))
    assert ret.status is ReturnStatus.NO_SERVICE and ret.recommended is None
    assert "21:37 이후" in ret.reasons[0]


def test_after_midnight_service_counts():
    late_bus = Service(service_type="심야 우등", seat_class="심야 우등", depart_at=k("01:30", "2026-11-25"),
                       arrive_at=k("04:40", "2026-11-25"), fare_krw=36000)
    ret = choose_return([late_bus], BACK_ACCESS, BACK_EGRESS, k("23:30"))
    assert ret.status is ReturnStatus.SELECTED
    assert ret.recommended.home_arrive_at == k("05:04", "2026-11-25")


def test_end_unknown_uses_same_class_representative_fare():
    outbound = svc("10:00", 190, 30000, "우등")
    inbound = [svc("16:00", 190, 30000, "우등"), svc("17:00", 190, 30000, "우등"), svc("18:00", 190, 33200, "우등"),
               svc("16:30", 190, 20300, "일반")]
    ret = choose_return(inbound, BACK_ACCESS, BACK_EGRESS, None, outbound=outbound)
    assert ret.status is ReturnStatus.END_UNKNOWN and ret.recommended is None and ret.ready_at is None
    assert ret.fare_krw == 30000
    assert "같은 등급" in ret.fare_basis
    assert "종료 미확인" in ret.reasons[0]


def test_representative_fare_fallbacks():
    assert representative_fare([svc("16:00", fare=20300, cls="일반")], svc("10:00", cls="우등")) == (
        20300, "귀가 방향 전체의 귀가 방향 대표 요금")
    assert representative_fare([svc("16:00", fare=None)], None) == (None, "귀가 방향 요금 없음")
    fare, _ = representative_fare([svc("16:00", fare=30000), svc("17:00", fare=20000)], None)
    assert fare == 20000  # 횟수가 같으면 싼 쪽


# ---- 왕복 비용 ----

def test_round_trip_sum():
    out = svc("10:20")
    ret = choose_return([svc("15:51")], BACK_ACCESS, BACK_EGRESS, k("15:00"))
    cost = round_trip_cost(out, ACCESS, EGRESS, ret, BACK_ACCESS, BACK_EGRESS)
    assert cost.outbound_krw == 1500 + 37500 + 1550
    assert cost.return_krw == 1550 + 37500 + 1500
    assert cost.round_trip_krw == 81100 and cost.decided and cost.pending == []
    assert [i.label for i in cost.items][1] == "가는 편 KTX 1 10:20발"


@pytest.mark.parametrize("missing", ["intercity", "city", "return"])
def test_missing_fare_makes_total_pending(missing):
    out = svc("10:20", fare=None if missing == "intercity" else 37500)
    access = CityLeg(duration_min=14, rides=1, fare_krw=None if missing == "city" else 1500)
    ret = choose_return([svc("15:51", fare=None if missing == "return" else 37500)], BACK_ACCESS, BACK_EGRESS, k("15:00"))
    cost = round_trip_cost(out, access, EGRESS, ret, BACK_ACCESS, BACK_EGRESS)
    assert cost.round_trip_krw is None and not cost.decided
    assert len(cost.pending) == 1 and "요금을 확인하지 못했습니다" in cost.pending[0]
    if missing == "return":
        assert cost.outbound_krw == 40550 and cost.return_krw is None   # 확인된 쪽은 남김


def test_end_unknown_cost_uses_representative_fare():
    out = svc("10:20")
    ret = choose_return([svc("15:51"), svc("16:21")], BACK_ACCESS, BACK_EGRESS, None, outbound=out)
    cost = round_trip_cost(out, ACCESS, EGRESS, ret, BACK_ACCESS, BACK_EGRESS)
    assert cost.round_trip_krw == 81100
    assert "대표 요금" in cost.items[4].label


# ---- 녹화 데이터 (S1: 14:00~15:00) ----

def test_s1_recorded_train_round_trip(s1):
    r = s1.train
    out = choose_outbound(r.outbound, r.access, r.egress, k("14:00")).recommended
    ret = choose_return(r.inbound, r.back_access, r.back_egress, k("15:00"), outbound=out.service)
    assert ret.ready_at == k("15:37")
    assert ret.recommended.service.label() == "KTX 341 15:51발"
    assert ret.recommended.home_arrive_at == k("18:05")
    assert ret.later.service.label() == "KTX 343 16:21발"
    cost = round_trip_cost(out.service, r.access, r.egress, ret, r.back_access, r.back_egress)
    assert cost.round_trip_krw == 81100   # S1 예산 12만 원 안


def test_s1_recorded_bus_round_trip(s1):
    r = next(x for x in s1.routes if x.from_name == "서대구고속버스터미널")
    out = choose_outbound(r.outbound, r.access, r.egress, k("14:00")).recommended
    ret = choose_return(r.inbound, r.back_access, r.back_egress, k("15:00"), outbound=out.service)
    assert ret.recommended.service.label() == "우등 15:30발"
    assert round_trip_cost(out.service, r.access, r.egress, ret, r.back_access, r.back_egress).round_trip_krw == 66100


def test_s1_recorded_return_city_leg_called_separately(s1):
    r = s1.train
    assert r.back_access is not r.egress and r.back_egress is not r.access  # 귀가 방향 T4 를 따로 호출한 값


# ---- 동선 타임라인 (환승 여유·대기 표시) ----

def _rows(segs):
    return [(g.kind.value, g.label, f"{g.start_at:%H:%M}", g.duration_min) for g in segs]


def test_outbound_timeline_shows_transfer_buffers(s1):
    from app.agents.judge_rules import outbound_timeline

    r = s1.train
    out = choose_outbound(r.outbound, r.access, r.egress, k("14:00")).recommended
    assert _rows(outbound_timeline(out, r.from_name, r.to_name)) == [
        ("point", "집 출발", "09:56", None),
        ("move", "시내 이동 (집 → 동대구)", "09:56", 14),
        ("buffer", "환승 여유 (동대구)", "10:10", 10),
        ("move", "KTX 392 10:20발 (동대구 → 수서)", "10:20", 103),
        ("buffer", "환승 여유 (수서)", "12:03", 10),
        ("move", "시내 이동 (수서 → 면접장)", "12:13", 27),
        ("point", "면접장 도착", "12:40", None),
        ("buffer", "면접 전 여유 (기준 45분)", "12:40", 80),
        ("point", "면접 시작", "14:00", None),
    ]


def test_return_timeline_shows_buffers_and_wait(s1):
    from app.agents.judge_rules import return_timeline

    r = s1.train
    out = choose_outbound(r.outbound, r.access, r.egress, k("14:00")).recommended
    ret = choose_return(r.inbound, r.back_access, r.back_egress, k("15:00"), outbound=out.service).recommended
    rows = _rows(return_timeline(ret, r.to_name, r.from_name))
    assert ("buffer", "환승 여유 (수서)", "15:27", 10) in rows
    assert ("wait", "귀가편 대기 (수서)", "15:37", 14) in rows
    assert ("buffer", "환승 여유 (동대구)", "17:41", 10) in rows
    assert rows[-1] == ("point", "집 도착", "18:05", None)


def test_return_timeline_without_wait():
    from app.agents.judge_rules import return_timeline

    ret = choose_return([svc("15:37")], BACK_ACCESS, BACK_EGRESS, k("15:00")).recommended
    assert all(g.kind.value != "wait" for g in return_timeline(ret))


def test_outbound_timeline_late_arrival():
    from app.agents.judge_rules import check_outbound, outbound_timeline

    late = check_outbound(svc("13:00"), ACCESS, EGRESS, k("14:00"))  # 14:43 + 37 → 15:20 도착
    seg = outbound_timeline(late)[-2]
    assert seg.label == "면접 시작보다 80분 늦게 도착" and seg.duration_min == -80
    assert outbound_timeline(late)[0].view()["start_at"] == "2026-11-24T12:36:00+09:00"
