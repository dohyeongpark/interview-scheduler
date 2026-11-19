"""계획 수정 경고 (SPEC §6.4 PATCH /api/plans/{id}). 순수 함수 — 저장소·네트워크 없음.

- 면접장 도착(outbound_arrive_at)이 도착 기준(면접 시작 − 도착 여유)보다 늦음
- 귀가 출발(return_depart_at)이 면접 종료보다 이름
- 출발이 도착보다 늦거나 같음 → 오류 (경고가 아니라 거부)
- 전날 이동: 체크인 날짜가 이동 날짜(plan_date)와 다름
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.agents.timeutil import to_kst
from app.schemas.plan import TravelPlan

DEFAULT_ARRIVAL_BUFFER_MIN = 45


class PlanEditError(ValueError):
    """거부해야 하는 수정 (예: 출발이 도착보다 늦음)."""


def plan_warnings(plan: TravelPlan, arrival_buffer_min: int | None = None) -> list[str]:
    buffer = arrival_buffer_min or DEFAULT_ARRIVAL_BUFFER_MIN
    iv = plan.interview
    out: list[str] = []
    for leg, dep, arr in (("가는 편", plan.outbound_depart_at, plan.outbound_arrive_at),
                          ("귀가편", plan.return_depart_at, plan.return_arrive_at)):
        if dep and arr and to_kst(arr) <= to_kst(dep):
            raise PlanEditError(f"{leg}의 도착 시각이 출발 시각보다 빠르거나 같습니다.")
    if iv.start_at and plan.kind != "OVERNIGHT":
        deadline = to_kst(iv.start_at) - timedelta(minutes=buffer)
        arrive = to_kst(plan.outbound_arrive_at)
        if arrive > deadline:
            late = int((arrive - deadline).total_seconds() // 60)
            out.append(f"면접장 도착 {arrive:%H:%M} 이 도착 기준 {deadline:%H:%M}(면접 {buffer}분 전)보다 {late}분 늦습니다.")
    if iv.end_at and plan.return_depart_at and to_kst(plan.return_depart_at) < to_kst(iv.end_at):
        out.append(f"귀가편 출발 {to_kst(plan.return_depart_at):%H:%M} 이 면접 종료 {to_kst(iv.end_at):%H:%M} 보다 이릅니다.")
    if plan.kind == "OVERNIGHT" and plan.check_in_date and plan.check_in_date != plan.plan_date:
        out.append(f"체크인 날짜 {plan.check_in_date:%m/%d} 가 이동 날짜 {plan.plan_date:%m/%d} 와 다릅니다.")
    if plan.needs_review:
        out.append("면접 일시·장소가 바뀌어 다시 확인이 필요한 계획입니다.")
    return out


def save_warnings(plan: TravelPlan, interview: dict[str, Any] | None) -> list[str]:
    out = []
    if interview and interview.get("status") != "CONFIRMED":
        out.append("면접 정보가 아직 확인되지 않았습니다. 면접 일시·장소를 확인해 주세요.")
    if plan.over_budget:
        out.append("왕복 교통비가 예산을 넘는 안입니다.")
    return out
