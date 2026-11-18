"""동선 안 구성·예산 판정 (SPEC §5.2, §5.3) — 녹화한 S1~S3 데이터 + 손으로 만든 경우."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from conftest import route_data

from app.agents.judge_options import (BudgetStatus, JudgeInput, PlanKind, RouteData, Variant, budget_verdict,
                                      judge)
from app.agents.judge_rules import CityLeg, Constraints, CostItem, RoundTripCost, Service


def k(hhmm: str, day: str = "2026-11-24") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00+09:00")


def by_kind(res):
    return {o.kind: o for o in res.options}


# ---- S1: 14:00~15:00, 예산 12만 ----

def test_s1_same_day_and_budget(s1):
    res = judge([route_data(r) for r in s1.routes],
                JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=120000))
    assert res.satisfied and res.relax == []
    opts = by_kind(res)
    assert set(opts) == {PlanKind.SAME_DAY, PlanKind.BUDGET}  # 전날 시간표를 조회하지 않았으므로 OVERNIGHT 없음

    same = opts[PlanKind.SAME_DAY]
    assert same.route == "TRAIN 동대구→수서"
    assert same.outbound.service.label() == "KTX 392 10:20발"
    assert same.return_choice.recommended.service.label() == "KTX 341 15:51발"
    assert same.cost.round_trip_krw == 81100
    assert same.budget.status is BudgetStatus.WITHIN
    assert [a.service.label() for a in same.outbound_alternatives] == ["KTX 318 10:01발", "KTX 320 10:59발"]
    assert same.option_id == "SAME_DAY:TRAIN:동대구->수서"

    cheap = opts[PlanKind.BUDGET]
    assert cheap.outbound.service.label() == "일반 07:00발"
    assert cheap.return_choice.recommended.service.label() == "일반 17:30발"
    assert cheap.cost.round_trip_krw == 46700


def test_s1_tight_budget_marks_over_without_replan(s1):
    res = judge([route_data(r) for r in s1.routes],
                JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=60000))
    assert res.satisfied  # 예산 초과만으로는 재계획하지 않음
    opts = by_kind(res)
    assert opts[PlanKind.SAME_DAY].budget.status is BudgetStatus.OVER
    assert "21,100원 초과" in opts[PlanKind.SAME_DAY].budget.message
    assert opts[PlanKind.BUDGET].budget.status is BudgetStatus.WITHIN


def test_s1_view_has_timelines(s1):
    res = judge([route_data(r) for r in s1.routes], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00")))
    v = by_kind(res)[PlanKind.SAME_DAY].view()
    assert v["budget"]["status"] == "NO_BUDGET"
    assert any(g["label"] == "환승 여유 (동대구)" for g in v["timeline_outbound"])
    assert v["timeline_return"][-1]["label"] == "집 도착"


# ---- S2: 09:00, 07:30 이후 출발 ----

S2 = dict(interview_start=k("09:00"), constraints=Constraints(earliest_departure=k("07:30")), budget_krw=150000)


def test_s2_first_round_not_satisfied_with_relax(s1):
    res = judge([route_data(r) for r in s1.routes], JudgeInput(**S2))
    assert not res.satisfied and res.options == []
    assert len([e for e in res.excluded if e.kind is PlanKind.SAME_DAY]) == 4
    assert res.relax[0] == "출발을 05:24로 당기면 당일 이동이 가능합니다 (KTX 302 05:48발)"
    assert "가장 빨라도 10:40에 도착" in res.relax[1]


def test_s2_replan_with_prev_day_is_overnight(s1):
    res = judge([route_data(r, with_prev_day=True) for r in s1.routes], JudgeInput(**S2))
    assert res.satisfied
    ov = by_kind(res)[PlanKind.OVERNIGHT]
    assert ov.mode == "TRAIN"                                         # 열차 > 고속버스, 열차 중 왕복이 싼 경로
    assert ov.route == "TRAIN 서대구→수서" and ov.cost.round_trip_krw == 80600
    assert ov.outbound.service.depart_at.date().isoformat() == "2026-11-23"
    assert ov.outbound.home_depart_at >= k("07:30", "2026-11-23")    # 희망 출발은 전날 같은 시각에 적용
    assert ov.outbound.venue_arrive_at <= k("21:00", "2026-11-23")
    assert ov.budget.lodging_cap_krw == 150000 - ov.cost.round_trip_krw
    assert "1박" in ov.budget.message
    assert "숙소를 정한 뒤 확인" in ov.notes[-1]
    assert ov.timeline_outbound[-1]["label"] == "면접장 근처(숙소) 도착"  # 면접 전 여유·면접 시작은 넣지 않음


def test_overnight_with_lodging_leg_gives_depart_by(s1):
    routes = [route_data(r, with_prev_day=True) for r in s1.routes]
    routes = [r.model_copy(update={"lodging_leg": CityLeg(duration_min=12, rides=1, fare_krw=1550)}) for r in routes]
    ov = by_kind(judge(routes, JudgeInput(**S2)))[PlanKind.OVERNIGHT]
    assert ov.lodging_depart_by == k("08:03")  # 09:00 − 45 − 12
    assert "08:03에 출발" in ov.notes[-1]


# ---- S3: 08:00, 08:00 이후 출발, 당일만 ----

def test_s3_not_satisfied_and_overnight_excluded(s1):
    res = judge([route_data(r, with_prev_day=True) for r in s1.routes],
                JudgeInput(interview_start=k("08:00"), constraints=Constraints(earliest_departure=k("08:00")),
                           allow_overnight=False))
    assert not res.satisfied
    assert any(e.kind is PlanKind.OVERNIGHT and "사용자 조건" in e.reason for e in res.excluded)
    assert not any("당기면" in x for x in res.relax)         # 첫차로도 불가
    assert "전날 이동을 허용하면" in res.relax[-1]


# ---- 예산 판정 ----

def cost(total: int | None) -> RoundTripCost:
    return RoundTripCost(items=[CostItem(label="x", fare_krw=total)], outbound_krw=total, return_krw=0,
                         round_trip_krw=total, pending=[] if total is not None else ["x"])


@pytest.mark.parametrize(("total", "budget", "lodging", "status", "cap"), [
    (81100, None, False, BudgetStatus.NO_BUDGET, None),
    (None, 100000, False, BudgetStatus.PENDING, None),
    (81100, 81100, False, BudgetStatus.WITHIN, None),
    (81100, 80000, False, BudgetStatus.OVER, None),
    (66100, 150000, True, BudgetStatus.WITHIN, 83900),
    (66100, 66100, True, BudgetStatus.OVER, 0),
    (66100, 60000, True, BudgetStatus.OVER, -6100),
])
def test_budget_verdict(total, budget, lodging, status, cap):
    v = budget_verdict(cost(total), budget, lodging)
    assert v.status is status and v.lodging_cap_krw == cap


# ---- 손으로 만든 경우 ----

def svc(dep: str, fare: int | None, cls: str, minutes: int = 100) -> Service:
    return Service(service_type=cls, seat_class=cls, depart_at=k(dep), arrive_at=k(dep) + timedelta(minutes=minutes),
                   fare_krw=fare)


LEG = CityLeg(duration_min=10, rides=1, fare_krw=1000)


def route(mode: str = "EXPRESS_BUS", outbound=None, inbound=None, **kw) -> RouteData:
    return RouteData(mode=mode, from_name="A", to_name="B", access=LEG, egress=LEG, back_access=LEG, back_egress=LEG,
                     outbound=outbound if outbound is not None else [], inbound=inbound or [svc("16:00", 20000, "우등")],
                     **kw)


def test_over_budget_offers_cheaper_class_alongside():
    r = route("TRAIN", outbound=[svc("10:00", 50000, "KTX"), svc("10:00", 20000, "무궁화")],
              inbound=[svc("16:00", 50000, "KTX"), svc("16:00", 20000, "무궁화")])
    inp = JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=60000)
    res = judge([r], inp)
    same = [o for o in res.options if o.kind is PlanKind.SAME_DAY]
    assert [o.variant for o in same] == [None, Variant.CHEAPER_CLASS]   # 바꾸지 않고 둘 다 보여 줌
    base, cheaper = same
    assert base.outbound.service.service_type == "KTX" and base.budget.status is BudgetStatus.OVER  # 104000 ≤ 120000
    assert cheaper.outbound.service.service_type == "무궁화" and cheaper.budget.status is BudgetStatus.WITHIN
    assert cheaper.option_id == "SAME_DAY:TRAIN:A->B:CHEAPER_CLASS"
    assert "저렴한 등급" in cheaper.notes[-1]

    rich = [o for o in judge([r], inp.model_copy(update={"budget_krw": 200000})).options]
    assert len(rich) == 1 and rich[0].outbound.service.service_type == "KTX" and rich[0].notes == []


def test_over_twice_budget_is_excluded_but_still_satisfied():
    r = route("TRAIN", outbound=[svc("10:00", 50000, "KTX")], inbound=[svc("16:00", 50000, "KTX")])
    res = judge([r], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=50000))
    assert res.satisfied and res.options == []          # 예산 때문에 재계획하지 않음
    assert "2배를 넘습니다" in res.excluded[0].reason      # 104000 > 100000
    assert "52,000원 이상으로 늘리면" in res.relax[0]


def test_s1_budget_twice_rule(s1):
    res = judge([route_data(r) for r in s1.routes],
                JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=30000))
    assert [o.kind for o in res.options] == [PlanKind.BUDGET]          # 46,700원 ≤ 6만, OVER 로 표시
    assert res.options[0].budget.status is BudgetStatus.OVER
    assert any(e.kind is PlanKind.SAME_DAY and "2배" in e.reason for e in res.excluded)  # KTX 81,100원 > 6만


def test_no_services_is_excluded():
    res = judge([route(outbound=[])], JudgeInput(interview_start=k("14:00")))
    assert not res.satisfied
    assert res.excluded[0].reason == "면접 당일 운행하는 편이 없습니다"


def test_budget_option_skipped_when_not_cheaper():
    r = route(outbound=[svc("10:00", 20000, "우등")])
    res = judge([r], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00")))
    assert set(by_kind(res)) == {PlanKind.SAME_DAY}


def test_same_day_prefers_later_home_departure():
    early = route("TRAIN", outbound=[svc("08:00", 30000, "KTX")]).model_copy(update={"from_name": "early"})
    late = route("TRAIN", outbound=[svc("11:00", 40000, "KTX")]).model_copy(update={"from_name": "late"})
    same = by_kind(judge([early, late], JudgeInput(interview_start=k("14:00"))))[PlanKind.SAME_DAY]
    assert same.route == "TRAIN late→B"


def test_return_no_service_is_marked():
    r = route(outbound=[svc("10:00", 20000, "우등")], inbound=[svc("12:00", 20000, "우등")])
    res = judge([r], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00")))
    same = by_kind(res)[PlanKind.SAME_DAY]
    assert res.satisfied                                   # 충족으로 두되
    assert same.has_return is False and same.view()["return"]["available"] is False
    assert same.notes[0] == "귀가편이 없는 동선입니다 (면접 당일 귀가 불가)"
    assert same.timeline_return == []


def test_route_with_return_wins_over_later_departure_without_return():
    no_ret = route("TRAIN", outbound=[svc("11:00", 30000, "KTX")], inbound=[svc("12:00", 30000, "KTX")]) \
        .model_copy(update={"from_name": "noret"})
    with_ret = route("TRAIN", outbound=[svc("09:00", 30000, "KTX")], inbound=[svc("16:00", 30000, "KTX")]) \
        .model_copy(update={"from_name": "ret"})
    same = by_kind(judge([no_ret, with_ret], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"))))
    assert same[PlanKind.SAME_DAY].route == "TRAIN ret→B"   # 집 출발이 더 늦어도 귀가편 없는 경로는 뒤


def test_options_without_return_listed_last():
    # 당일 안: 열차(귀가편 없음) / 전날 이동 안: 버스(당일 편은 늦지만 전날 편이 있고 귀가편 있음)
    train = route("TRAIN", outbound=[svc("10:00", 30000, "KTX")], inbound=[svc("12:00", 30000, "KTX")])
    prev_bus = Service(service_type="우등", seat_class="우등", depart_at=k("15:00", "2026-11-23"),
                       arrive_at=k("18:10", "2026-11-23"), fare_krw=30000)
    bus = route("EXPRESS_BUS", outbound=[svc("13:00", 30000, "우등")], inbound=[svc("16:00", 30000, "우등")],
                outbound_prev_day=[prev_bus])
    res = judge([train, bus], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00")))
    assert [(o.kind, o.has_return) for o in res.options] == [(PlanKind.OVERNIGHT, True), (PlanKind.SAME_DAY, False)]
