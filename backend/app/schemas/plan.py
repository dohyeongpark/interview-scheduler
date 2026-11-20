"""이동 계획 (SPEC §6.3 travel_plans + 연결된 면접 요약).

M1 에서는 L2 가 읽는 조회 모델로만 쓴다. 저장·수정 API 는 M4.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel

BookingStatus = Literal["NOT_BOOKED", "BOOKED"]


class InterviewSummary(BaseModel):
    id: int
    company: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    location_name: str | None = None
    address: str | None = None


class TravelPlan(BaseModel):
    id: int
    interview_id: int
    plan_date: date
    kind: Literal["SAME_DAY", "OVERNIGHT", "BUDGET"]
    outbound_legs: list[Any]
    outbound_depart_at: datetime
    outbound_arrive_at: datetime
    return_legs: list[Any] | None = None
    return_depart_at: datetime | None = None
    return_arrive_at: datetime | None = None
    outbound_cost_krw: int | None = None
    return_cost_krw: int | None = None
    round_trip_cost_krw: int | None = None
    lodging_cap_krw: int | None = None
    lodging_area: str | None = None
    over_budget: bool = False
    needs_review: bool = False
    outbound_status: BookingStatus = "NOT_BOOKED"
    return_status: BookingStatus = "NOT_BOOKED"
    booking_due_date: date
    lodging_status: str | None = None
    lodging_name: str | None = None
    check_in_date: date | None = None
    lodging_address: str | None = None
    calendar_event_ids: dict[str, str] | list[str] | None = None
    created_at: datetime
    updated_at: datetime

    interview: InterviewSummary
