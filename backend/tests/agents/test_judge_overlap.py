"""겹침 판정 — 계획 간 겹침(FR-15)과 겹치는 기존 일정(FR-23, 표시 전용)."""
from __future__ import annotations

from datetime import date, datetime

import pytest
from conftest import route_data

from app.agents.judge_options import JudgeInput, PlanKind, judge
from app.agents.judge_overlap import (Phase, TravelWindow, _window, find_plan_overlaps, find_overlapping_events,
                                      window_of_plan)
from app.schemas.plan import InterviewSummary, TravelPlan


def k(hhmm: str, day: str = "2026-11-24") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00+09:00")


def ev(title: str, s: str, e: str, day: str = "2026-11-24", **kw) -> dict:
    """L1 출력 형식 그대로 (문자열 시각)."""
    return {"title": title, "start_at": f"{day}T{s}:00+09:00", "end_at": f"{day}T{e}:00+09:00",
            "all_day": False, "created_by_agent": False, **kw}


def win(dep: str, start: str, end: str | None, home: str | None, plan_id: int | None = None,
        dep_day: str = "2026-11-24") -> TravelWindow:
    return _window(k(dep, dep_day), k(start), k(end) if end else None, k(home) if home else None,
                   plan_id=plan_id, label=f"회사{plan_id}" if plan_id else None)


# ---- 이동 구간 ----

@pytest.mark.parametrize("end, home, expected_end", [
    ("15:00", "18:05", "18:05"),   # 귀가편 있음 → 집 도착
    ("15:00", None, "15:00"),      # 귀가편 없음 → 면접 종료
    (None, None, "14:00"),         # 종료 미확인 → 면접 시작
])
def test_window_end_fallbacks(end, home, expected_end):
    assert win("09:56", "14:00", end, home).end_at == k(expected_end)


def test_window_of_saved_plan():
    plan = TravelPlan(
        id=7, interview_id=3, plan_date=date(2026, 11, 24), kind="SAME_DAY", outbound_legs=[],
        outbound_depart_at=k("09:56"), outbound_arrive_at=k("12:40"), return_arrive_at=k("18:05"),
        booking_due_date=date(2026, 11, 17), created_at=k("09:00"), updated_at=k("09:00"),
        interview=InterviewSummary(id=3, company="가나전자", start_at=k("14:00"), end_at=k("15:00")))
    w = window_of_plan(plan)
    assert (w.start_at, w.end_at, w.plan_id, w.label) == (k("09:56"), k("18:05"), 7, "가나전자")
    no_start = plan.model_copy(update={"interview": InterviewSummary(id=3)})
    assert window_of_plan(no_start) is None


# ---- 계획 간 겹침 (FR-15) ----

def test_two_interviews_same_day_overlap():
    a = win("09:56", "14:00", "15:00", "18:05", plan_id=1)
    b = win("15:30", "19:00", "20:00", "23:10", plan_id=2)
    [o] = find_plan_overlaps(a, [b])
    assert o.plan_id == 2 and (o.overlap_start, o.overlap_end) == (k("15:30"), k("18:05"))
    assert o.view()["message"] == "회사2 이동 계획(11/24 15:30~23:10)과 15:30~18:05 겹칩니다"


def test_plan_overlap_edges():
    a = win("09:56", "14:00", "15:00", "18:05", plan_id=1)
    touching = win("18:05", "20:00", None, None, plan_id=2)       # a 가 끝나는 시각에 출발 → 겹치지 않음
    itself = win("09:56", "14:00", "15:00", "18:05", plan_id=1)   # 수정 중인 자기 자신
    other_day = _window(k("09:00", "2026-11-25"), k("14:00", "2026-11-25"), None, None, plan_id=3)
    assert find_plan_overlaps(a, [touching, itself, other_day]) == []


def test_overnight_plan_overlaps_previous_day_plan():
    overnight = win("12:24", "09:00", "10:00", "14:30", plan_id=1, dep_day="2026-11-23")  # 전날 출발
    prev_day = _window(k("13:00", "2026-11-23"), k("16:00", "2026-11-23"), k("17:00", "2026-11-23"),
                       k("20:00", "2026-11-23"), plan_id=2)
    assert [o.plan_id for o in find_plan_overlaps(overnight, [prev_day])] == [2]


def test_plan_overlaps_sorted_by_start():
    a = win("06:00", "14:00", "15:00", "22:00", plan_id=1)
    later, earlier = win("16:00", "18:00", None, None, plan_id=2), win("07:00", "09:00", None, None, plan_id=3)
    assert [o.plan_id for o in find_plan_overlaps(a, [later, earlier])] == [3, 2]


# ---- 겹치는 기존 일정 (FR-23, 표시 전용) ----

W = win("09:56", "14:00", "15:00", "18:05")


def test_overlap_on_way_and_back():
    found = find_overlapping_events(W, [ev("치과", "11:00", "12:00"), ev("스터디", "17:00", "19:00")])
    assert [(c.title, c.phase) for c in found] == [("치과", Phase.OUTBOUND), ("스터디", Phase.RETURN)]
    assert found[0].view()["message"] == "가는 길에 겹치는 일정: '치과' 11:00~12:00"
    assert all(c.while_moving for c in found)


def test_events_not_counted():
    events = [
        ev("휴가", "00:00", "23:59", all_day=True),             # 종일 일정
        ev("[예매] 가는 편", "10:00", "10:30", created_by_agent=True),  # 에이전트가 만든 일정
        ev("아침 운동", "08:00", "09:56"),                       # 출발 시각에 끝남
        ev("저녁 약속", "18:05", "20:00"),                       # 집 도착 시각에 시작
    ]
    assert find_overlapping_events(W, events) == []


def test_interview_time_event_is_reported():
    [c] = find_overlapping_events(W, [ev("가나전자 면접", "14:00", "15:00")])   # 그 면접일 수도, 다른 일정일 수도
    assert c.phase is Phase.INTERVIEW and not c.while_moving
    assert c.view()["message"] == "면접 시간에 겹치는 일정: '가나전자 면접' 14:00~15:00"
    assert c.view()["while_moving"] is False


def test_interview_time_with_end_unknown_checks_start_only():
    w = win("09:56", "14:00", None, None)
    assert [c.phase for c in find_overlapping_events(w, [ev("회의", "13:30", "14:30")])] == [Phase.OUTBOUND]
    assert [c.phase for c in find_overlapping_events(w, [ev("회의", "14:00", "14:30")])] == [Phase.INTERVIEW]
    assert find_overlapping_events(w, [ev("회의", "14:30", "15:00")]) == []   # 종료를 모르므로 시작 이후는 판정 안 함


def test_event_spanning_interview_counts_once_as_moving():
    [c] = find_overlapping_events(W, [ev("세미나", "13:00", "16:00")])
    assert c.phase is Phase.OUTBOUND and c.while_moving   # 이동 중 겹침이 면접 시간 겹침보다 먼저


def test_after_interview_not_judged_when_end_unknown_or_no_return():
    events = [ev("스터디", "17:00", "19:00")]
    assert find_overlapping_events(win("09:56", "14:00", None, None), events) == []       # 종료 미확인
    assert find_overlapping_events(win("09:56", "14:00", "15:00", None), events) == []    # 귀가편 없음


def test_datetime_values_also_accepted():
    e = {"title": "치과", "start_at": k("11:00"), "end_at": k("12:00")}
    assert len(find_overlapping_events(W, [e])) == 1


# ---- judge 연결 (녹화 S1: 당일 09:56~18:05, 저가형 06:26~21:14) ----

def run(s1, events, end="15:00"):
    return judge([route_data(r) for r in s1.routes],
                 JudgeInput(interview_start=k("14:00"), interview_end=k(end) if end else None,
                            schedule_events=events))


def test_no_events_no_overlaps(s1):
    res = run(s1, [])
    assert res.satisfied and all(o.overlapping_events == [] for o in res.options)
    assert res.options[0].view()["overlapping_events"] == []


def test_overlapping_events_listed_per_option(s1):
    res = run(s1, [ev("아침 운동", "08:00", "09:00")])   # 저가형(06:26 출발)만 겹침
    same, cheap = res.options
    assert same.overlapping_events == []
    assert [(c.title, c.phase) for c in cheap.overlapping_events] == [("아침 운동", Phase.OUTBOUND)]
    assert cheap.view()["overlapping_events"][0]["message"] == "가는 길에 겹치는 일정: '아침 운동' 08:00~09:00"


@pytest.mark.parametrize("events", [
    [ev("아침 운동", "08:00", "09:00")],     # 저가형만 겹침
    [ev("가나전자 면접", "14:00", "15:00")],  # 면접 시간
    [ev("면접 스터디", "11:00", "12:00")],    # 두 안 모두 이동 중
])
def test_events_do_not_change_plan(s1, events):
    """일정이 없다고 보고 만든 결과와 안·순서·충족·완화 제안이 같다. 겹치는 일정 목록만 다르다."""
    base, res = run(s1, []), run(s1, events)
    assert res.satisfied == base.satisfied and res.relax == base.relax and res.excluded == base.excluded
    assert [o.option_id for o in res.options] == [o.option_id for o in base.options]
    assert [o.model_dump(exclude={"overlapping_events"}) for o in res.options] == \
        [o.model_dump(exclude={"overlapping_events"}) for o in base.options]
    assert any(o.overlapping_events for o in res.options)


def test_return_conflict(s1):
    res = run(s1, [ev("저녁 약속", "19:00", "20:00")])   # 당일 18:05 도착은 괜찮고 저가형 21:14 도착은 겹침
    found = {o.kind: [c.phase for c in o.overlapping_events] for o in res.options}
    assert found == {PlanKind.SAME_DAY: [], PlanKind.BUDGET: [Phase.RETURN]}


def test_return_conflict_ignored_when_end_unknown(s1):
    res = run(s1, [ev("저녁 약속", "19:00", "20:00")], end=None)
    assert all(o.overlapping_events == [] for o in res.options)


def test_interview_time_event_listed_on_every_option(s1):
    res = run(s1, [ev("가나전자 면접", "14:00", "15:00")])
    assert all([c.phase for c in o.overlapping_events] == [Phase.INTERVIEW] for o in res.options)
