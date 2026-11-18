"""제약 판단 계산식 (SPEC §5.2, FR-08). LLM·네트워크를 쓰지 않는 순수 함수.

입력은 Tool 출력을 그대로 받는다.
- Service.from_tool(T2 services[] 한 항목)
- CityLeg.from_tool(T4 data)

가는 편
  도착 기준 시각   = 면접 시작 − B(도착 여유)
  면접장 도착 시각 = 도시 간 편 도착 + X(환승 여유) + 시내 구간(도착역 → 면접장)
  집 출발 시각     = 도시 간 편 출발 − X − 시내 구간(집 → 출발역)
  충족 = 면접장 도착 ≤ 도착 기준 ∧ 집 출발 ≥ earliest_departure ∧ 환승 ≤ max_transfers

환승 횟수 = 탄 교통수단 수 − 1 (도보 제외). 집→역, 도시 간, 역→면접장 사이 갈아타기도 센다. [가정]
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from app.agents.timeutil import iso, minutes, to_kst

DEFAULT_ARRIVAL_BUFFER_MIN = 45   # [결정]
DEFAULT_TRANSFER_BUFFER_MIN = 10  # [결정]


# ---- 입력 ----

class Buffers(BaseModel):
    arrival_min: int = Field(default=DEFAULT_ARRIVAL_BUFFER_MIN, ge=0)
    transfer_min: int = Field(default=DEFAULT_TRANSFER_BUFFER_MIN, ge=0)


class Constraints(BaseModel):
    """하드 제약 (SPEC §2.1). 비어 있으면 검사하지 않는다."""
    earliest_departure: datetime | None = None  # 집 출발 하한
    max_transfers: int | None = Field(default=None, ge=0)
    prefer_cheap: bool = False  # 출발 시각이 같은 편 중 저렴한 편 우선 (예산이 빠듯할 때 켠다)


class CityLeg(BaseModel):
    """시내 구간 (T4 출력)."""
    duration_min: int = Field(ge=0)
    rides: int = Field(ge=0, description="탄 교통수단 수 (도보 제외)")
    fare_krw: int | None = None

    @classmethod
    def from_tool(cls, data: dict[str, Any]) -> "CityLeg":
        rides = sum(1 for leg in data.get("legs", []) if leg.get("mode") != "WALK")
        return cls(duration_min=data["duration_min"], rides=rides, fare_krw=data.get("fare_krw"))


class Service(BaseModel):
    """도시 간 한 편 (T2 services[] 항목)."""
    service_no: str | None = None
    service_type: str | None = None
    seat_class: str | None = None
    depart_at: datetime
    arrive_at: datetime
    fare_krw: int | None = None

    @classmethod
    def from_tool(cls, item: dict[str, Any]) -> "Service":
        return cls(service_no=item.get("service_no"), service_type=item.get("train_or_bus_type"),
                   seat_class=item.get("seat_class"), depart_at=to_kst(item["depart_at"]),
                   arrive_at=to_kst(item["arrive_at"]), fare_krw=item.get("fare_krw"))

    def label(self) -> str:
        name = " ".join(x for x in (self.service_type, self.service_no) if x)
        return f"{name} {self.depart_at:%H:%M}발".strip()


# ---- 출력 ----

class Violation(str, Enum):
    LATE = "LATE"                              # 면접장 도착이 도착 기준보다 늦음
    TOO_EARLY = "TOO_EARLY"                    # 집 출발이 earliest_departure 보다 이름
    TOO_MANY_TRANSFERS = "TOO_MANY_TRANSFERS"  # 환승 상한 초과


class OutboundCheck(BaseModel):
    service: Service
    home_depart_at: datetime
    venue_arrive_at: datetime
    deadline: datetime
    slack_min: int                  # 도착 기준까지 남는 분 (음수면 늦음)
    transfers: int
    violations: list[Violation]
    reasons: list[str]

    @property
    def ok(self) -> bool:
        return not self.violations


class OutboundChoice(BaseModel):
    """추천 편과 대안 편 (우선순위 순서는 ranked).

    잔여석을 확인할 수 없으므로 '늦어도 이 편까지'와 앞뒤 대안을 함께 준다 (SPEC §5.2).
      1 recommended : 도착 기준을 지키는 마지막 편
      2 earlier     : 추천 편 바로 앞의 충족 편 (추천 편 매진 대비)
      3 later       : 추천 편 바로 다음 편 (보통 불충족 — 몇 분 늦는지 안내)
    """
    recommended: OutboundCheck | None
    earlier: OutboundCheck | None
    later: OutboundCheck | None
    ranked: list[OutboundCheck] = Field(default_factory=list)  # 위 우선순위대로
    checked: int                               # 검사한 편 수
    satisfied: int                             # 충족한 출발 시각 수 (같은 시각의 여러 등급은 하나로 셈)
    # 충족 편이 없을 때 조건 완화 제안용 (SPEC §5.4 "출발을 07:00으로 당기면 가능합니다")
    needs_earlier_departure: OutboundCheck | None = None  # 희망 출발 조건만 풀면 되는 마지막 편
    fastest_allowed: OutboundCheck | None = None          # 희망 출발을 지키는 편 중 가장 빨리 도착하는 편


# ---- 계산 ----

def deadline_for(interview_start: datetime, buffers: Buffers) -> datetime:
    return to_kst(interview_start) - minutes(buffers.arrival_min)


def check_outbound(service: Service, access: CityLeg, egress: CityLeg, interview_start: datetime,
                   buffers: Buffers | None = None, constraints: Constraints | None = None) -> OutboundCheck:
    b, c = buffers or Buffers(), constraints or Constraints()
    x = minutes(b.transfer_min)
    deadline = deadline_for(interview_start, b)
    home_depart = service.depart_at - x - minutes(access.duration_min)
    venue_arrive = service.arrive_at + x + minutes(egress.duration_min)
    transfers = access.rides + egress.rides  # (access + 도시 간 1 + egress) − 1
    slack = int((deadline - venue_arrive).total_seconds() // 60)

    violations: list[Violation] = []
    reasons: list[str] = []
    if venue_arrive > deadline:
        violations.append(Violation.LATE)
        reasons.append(f"면접장 도착 {venue_arrive:%H:%M} 가 도착 기준 {deadline:%H:%M} 보다 {-slack}분 늦음")
    if c.earliest_departure is not None and home_depart < to_kst(c.earliest_departure):
        early = int((to_kst(c.earliest_departure) - home_depart).total_seconds() // 60)
        violations.append(Violation.TOO_EARLY)
        reasons.append(f"집 출발 {home_depart:%H:%M} 가 희망 출발 {to_kst(c.earliest_departure):%H:%M} 보다 {early}분 이름")
    if c.max_transfers is not None and transfers > c.max_transfers:
        violations.append(Violation.TOO_MANY_TRANSFERS)
        reasons.append(f"환승 {transfers}회가 상한 {c.max_transfers}회를 넘음")

    return OutboundCheck(service=service, home_depart_at=home_depart, venue_arrive_at=venue_arrive,
                         deadline=deadline, slack_min=slack, transfers=transfers,
                         violations=violations, reasons=reasons)


# 출발 시각이 같은 편 사이의 우선순위 (작을수록 먼저) [결정 2026-11-18]
BUS_CLASS_RANK = {"우등": 0, "프리미엄": 1, "일반": 2}
TRAIN_CLASS_RANK = {
    "KTX": 0, "SRT": 0, "KTX-산천": 0, "KTX-이음": 0,
    "ITX": 1, "ITX-청춘": 1, "ITX-새마을": 1, "ITX-마음": 1,
    "새마을": 2,                       # [가정] ITX 와 무궁화 사이
    "무궁화": 3,
    "누리로": 4, "통근": 4,            # [가정] 무궁화 뒤
}
UNKNOWN_CLASS_RANK = 9


def class_rank(service: Service) -> int:
    name = (service.service_type or "").strip()
    if name in TRAIN_CLASS_RANK:
        return TRAIN_CLASS_RANK[name]
    for prefix in ("주말심야 ", "심야 ", "주말 "):  # 심야 우등 = 우등, 주말 프리미엄 = 프리미엄
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return BUS_CLASS_RANK.get(name, UNKNOWN_CLASS_RANK)


def _tie_key(chk: OutboundCheck, prefer_cheap: bool) -> tuple:
    fare = chk.service.fare_krw
    no_fare = fare is None
    if prefer_cheap:
        return (no_fare, fare or 0, class_rank(chk.service))
    return (class_rank(chk.service), no_fare, fare or 0)


def _best_per_departure(checks: list[OutboundCheck], prefer_cheap: bool) -> list[OutboundCheck]:
    """출발 시각마다 한 편만 남긴다 (등급·요금 우선순위). 출발 시각 순."""
    best: dict[datetime, OutboundCheck] = {}
    for k in checks:
        cur = best.get(k.service.depart_at)
        if cur is None or _tie_key(k, prefer_cheap) < _tie_key(cur, prefer_cheap):
            best[k.service.depart_at] = k
    return [best[t] for t in sorted(best)]


def choose_outbound(services: Iterable[Service], access: CityLeg, egress: CityLeg, interview_start: datetime,
                    buffers: Buffers | None = None, constraints: Constraints | None = None) -> OutboundChoice:
    """편마다 판정하고 추천 편·대안 편을 우선순위대로 고른다 (OutboundChoice 설명 참고).

    출발 시각이 같은 편은 등급(버스 우등>프리미엄>일반, 열차 KTX·SRT>ITX>무궁화)으로,
    prefer_cheap 이면 요금으로 하나만 고른다. 충족 편이 없으면 완화 제안용 값을 채운다.
    """
    c = constraints or Constraints()
    checks = [check_outbound(s, access, egress, interview_start, buffers, c) for s in services]
    ok = _best_per_departure([k for k in checks if k.ok], c.prefer_cheap)
    if not ok:
        only_early = [k for k in checks if k.violations == [Violation.TOO_EARLY]]
        allowed = [k for k in checks if Violation.TOO_EARLY not in k.violations]
        return OutboundChoice(
            recommended=None, earlier=None, later=None, checked=len(checks), satisfied=0,
            needs_earlier_departure=max(only_early, key=lambda k: k.home_depart_at, default=None),
            fastest_allowed=min(allowed, key=lambda k: k.venue_arrive_at, default=None),
        )

    recommended = ok[-1]
    earlier = ok[-2] if len(ok) >= 2 else None
    after = _best_per_departure([k for k in checks if k.service.depart_at > recommended.service.depart_at],
                                c.prefer_cheap)
    later = after[0] if after else None
    ranked = [k for k in (recommended, earlier, later) if k is not None]
    return OutboundChoice(recommended=recommended, earlier=earlier, later=later, ranked=ranked,
                          checked=len(checks), satisfied=len(ok))


def summarize(chk: OutboundCheck | None) -> dict[str, Any] | None:
    """응답·이벤트용 요약."""
    if chk is None:
        return None
    return {"service": chk.service.label(), "fare_krw": chk.service.fare_krw,
            "home_depart_at": iso(chk.home_depart_at), "venue_arrive_at": iso(chk.venue_arrive_at),
            "deadline": iso(chk.deadline), "slack_min": chk.slack_min, "transfers": chk.transfers,
            "ok": chk.ok, "reasons": chk.reasons}
