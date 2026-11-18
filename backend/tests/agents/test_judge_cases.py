"""M2 완료 기준 점검 (docs/PLAN.md M2): judge() 수준의 S1·종료 미확인·요금 없음, 판단 모듈의 import 제한.

S2(당일 불충족 → 전날 충족)·S3(불충족)·예산 초과는 test_judge_options.py 에 있다.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from conftest import route_data

from app.agents.judge_options import BudgetStatus, JudgeInput, PlanKind, RouteData, judge
from app.agents.judge_rules import CityLeg, ReturnStatus, Service

BACKEND = Path(__file__).resolve().parents[2]


def k(hhmm: str, day: str = "2026-11-24") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}:00+09:00")


def svc(dep: str, fare: int | None, cls: str = "KTX", minutes: int = 100) -> Service:
    return Service(service_type=cls, seat_class=cls, depart_at=k(dep), arrive_at=k(dep) + timedelta(minutes=minutes),
                   fare_krw=fare)


LEG = CityLeg(duration_min=10, rides=1, fare_krw=1000)


def train(outbound: list[Service], inbound: list[Service], access: CityLeg = LEG) -> RouteData:
    return RouteData(mode="TRAIN", from_name="A", to_name="B", access=access, egress=LEG, back_access=LEG,
                     back_egress=LEG, outbound=outbound, inbound=inbound)


def same_day(res):
    return next(o for o in res.options if o.kind is PlanKind.SAME_DAY)


# ---- S1: 14:00~15:00 → 도착 기준 13:15, 15시 이후 귀가편 ----

def test_s1_deadline_and_return_after_interview(s1):
    o = same_day(judge([route_data(r) for r in s1.routes],
                       JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=120000)))
    assert o.outbound.deadline == k("13:15")                   # 14:00 − 45분
    assert o.outbound.venue_arrive_at <= o.outbound.deadline and o.outbound.ok
    rc = o.return_choice.recommended
    assert o.return_choice.ready_at == k("15:37")              # 15:00 + 면접장→역 27 + 환승 10
    assert rc.service.depart_at >= k("15:00") and rc.service.depart_at >= o.return_choice.ready_at


# ---- 종료 미확인 ----

def test_end_unknown_keeps_plan_with_representative_return_fare(s1):
    o = same_day(judge([route_data(r) for r in s1.routes],
                       JudgeInput(interview_start=k("14:00"), budget_krw=120000)))
    assert o.return_choice.status is ReturnStatus.END_UNKNOWN
    assert o.has_return and o.return_choice.recommended is None   # 귀가편 시각은 정하지 않음
    assert o.timeline_return == []
    assert not any("귀가편이 없는" in n for n in o.notes)
    assert o.cost.round_trip_krw == 81100                         # 같은 등급 귀가 대표 요금으로 예산 반영
    assert o.budget.status is BudgetStatus.WITHIN
    v = o.view()["return"]
    assert v["status"] == "END_UNKNOWN" and v["service"] is None and "같은 등급" in v["fare_basis"]


# ---- 요금 없음 → 판단 보류 ----

def test_missing_intercity_fare_is_pending_not_excluded():
    r = train([svc("10:00", None)], [svc("16:00", 50000)])
    res = judge([r], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=10000))
    assert res.satisfied
    o = same_day(res)                                             # 2배 규칙은 합계를 알 때만 → 제외되지 않음
    assert o.cost.round_trip_krw is None and o.cost.return_krw == 52000
    assert o.budget.status is BudgetStatus.PENDING and "보류" in o.budget.message
    assert len(o.cost.pending) == 1
    assert len(res.options) == 1                                  # 합계를 모르면 저렴한 등급 안도 만들지 않음


def test_missing_city_fare_is_pending():
    r = train([svc("10:00", 30000)], [svc("16:00", 30000)], access=CityLeg(duration_min=10, rides=1, fare_krw=None))
    o = same_day(judge([r], JudgeInput(interview_start=k("14:00"), interview_end=k("15:00"), budget_krw=100000)))
    assert o.budget.status is BudgetStatus.PENDING and o.cost.outbound_krw is None and o.cost.return_krw == 32000


# ---- 완료 기준: 판단 모듈은 LLM·네트워크·DB 를 import 하지 않음 ----

FORBIDDEN = ("langchain", "langchain_core", "langchain_openai", "langgraph", "openai", "httpx", "requests", "urllib3", "googleapiclient",
             "google", "sqlite3", "app.tools", "app.db", "app.agents.llm", "app.integrations", "app.repositories")


def test_judge_modules_import_no_llm_network_or_db():
    code = (
        "import sys\n"
        "import app.agents.timeutil, app.agents.judge_rules, app.agents.judge_options, app.agents.judge_overlap\n"
        f"bad = sorted(m for m in sys.modules if any(m == p or m.startswith(p + '.') for p in {FORBIDDEN!r}))\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""
