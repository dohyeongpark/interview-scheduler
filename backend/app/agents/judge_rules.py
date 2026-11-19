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
    # 동선 타임라인용
    interview_start: datetime
    access_min: int
    egress_min: int
    transfer_buffer_min: int
    arrival_buffer_min: int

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
                         violations=violations, reasons=reasons,
                         interview_start=to_kst(interview_start), access_min=access.duration_min,
                         egress_min=egress.duration_min, transfer_buffer_min=b.transfer_min,
                         arrival_buffer_min=b.arrival_min)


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


# ---- 귀가편 (SPEC §5.2) ----
#
#   면접 종료 시각 있음 → 귀가 터미널 도착 가능 = 종료 + 시내(면접장 → 터미널) + X
#                         귀가편 = 그 시각 이후 첫 편 (같은 경로·수단), 집 도착 = 도착 + X + 시내(터미널 → 집)
#   면접 종료 시각 없음 → 귀가편 시각을 정하지 않음 ("종료 미확인")
#                         요금은 가는 편과 같은 등급의 귀가 방향 대표 요금(가장 많이 나오는 요금)만 반영

class ReturnStatus(str, Enum):
    SELECTED = "SELECTED"          # 귀가편을 골랐음
    END_UNKNOWN = "END_UNKNOWN"    # 면접 종료 시각이 없어 귀가편 시각을 정하지 않음
    NO_SERVICE = "NO_SERVICE"      # 종료 후 탈 수 있는 편이 없음 (막차 이후)
    NOT_NEEDED = "NOT_NEEDED"      # 편도 — 귀가편을 계산하지 않음 [결정 2026-11-19]


class ReturnCheck(BaseModel):
    service: Service
    ready_at: datetime             # 귀가 터미널에 도착할 수 있는 시각
    home_arrive_at: datetime
    wait_min: int                  # 터미널에서 기다리는 분 (환승 여유 뒤)
    # 동선 타임라인용
    interview_end: datetime
    back_access_min: int
    back_egress_min: int
    transfer_buffer_min: int


class ReturnChoice(BaseModel):
    status: ReturnStatus
    ready_at: datetime | None = None
    recommended: ReturnCheck | None = None
    later: ReturnCheck | None = None           # 추천 귀가편을 놓쳤을 때 다음 편
    fare_krw: int | None = None                # 예산에 넣을 귀가 도시 간 요금
    fare_basis: str = ""                       # 요금을 어떻게 정했는지
    reasons: list[str] = Field(default_factory=list)


def _same_class(a: Service, b: Service) -> bool:
    return (a.seat_class or a.service_type) == (b.seat_class or b.service_type)


def representative_fare(services: Iterable[Service], like: Service | None) -> tuple[int | None, str]:
    """같은 등급 편들에서 가장 많이 나오는 요금. 같은 등급이 없으면 전체에서."""
    pool = [s for s in services if s.fare_krw is not None]
    same = [s for s in pool if like is not None and _same_class(s, like)]
    use, basis = (same, "가는 편과 같은 등급") if same else (pool, "귀가 방향 전체")
    if not use:
        return None, "귀가 방향 요금 없음"
    counts: dict[int, int] = {}
    for s in use:
        counts[s.fare_krw] = counts.get(s.fare_krw, 0) + 1  # type: ignore[index]
    fare = max(counts, key=lambda f: (counts[f], -f))      # 가장 많이 나오는 요금, 같으면 싼 쪽
    return fare, f"{basis}의 귀가 방향 대표 요금"


def choose_return(services: Iterable[Service], back_access: CityLeg, back_egress: CityLeg,
                  interview_end: datetime | None, outbound: Service | None = None,
                  buffers: Buffers | None = None, prefer_cheap: bool = False) -> ReturnChoice:
    """귀가편 선택. back_access = 면접장 → 귀가 터미널, back_egress = 도착 터미널 → 집 (T4 를 따로 호출한 값)."""
    b = buffers or Buffers()
    x = minutes(b.transfer_min)
    services = list(services)

    if interview_end is None:
        fare, basis = representative_fare(services, outbound)
        return ReturnChoice(status=ReturnStatus.END_UNKNOWN, fare_krw=fare, fare_basis=basis,
                            reasons=["면접 종료 시각이 없어 귀가편 시각을 정하지 않았습니다 (종료 미확인)"])

    ready = to_kst(interview_end) + minutes(back_access.duration_min) + x
    checks = [ReturnCheck(service=s, ready_at=ready, home_arrive_at=s.arrive_at + x + minutes(back_egress.duration_min),
                          wait_min=int((s.depart_at - ready).total_seconds() // 60),
                          interview_end=to_kst(interview_end), back_access_min=back_access.duration_min,
                          back_egress_min=back_egress.duration_min, transfer_buffer_min=b.transfer_min)
              for s in services if s.depart_at >= ready]
    if not checks:
        return ReturnChoice(status=ReturnStatus.NO_SERVICE, ready_at=ready,
                            reasons=[f"귀가 터미널 도착 가능 시각 {ready:%H:%M} 이후 출발하는 편이 없습니다"])

    def key(k: ReturnCheck) -> tuple:
        fare = k.service.fare_krw
        cls = class_rank(k.service)
        return (k.service.depart_at, *((fare is None, fare or 0, cls) if prefer_cheap else (cls, fare is None, fare or 0)))

    by_departure: dict[datetime, ReturnCheck] = {}
    for k in sorted(checks, key=key):
        by_departure.setdefault(k.service.depart_at, k)  # 같은 출발 시각에서는 우선순위가 가장 높은 편
    ordered = [by_departure[t] for t in sorted(by_departure)]
    rec = ordered[0]
    return ReturnChoice(status=ReturnStatus.SELECTED, ready_at=ready, recommended=rec,
                        later=ordered[1] if len(ordered) > 1 else None,
                        fare_krw=rec.service.fare_krw, fare_basis="선택한 귀가편 요금")


# ---- 왕복 비용 (예산 = 왕복 기준 [결정]) ----

class CostItem(BaseModel):
    label: str
    fare_krw: int | None


class RoundTripCost(BaseModel):
    items: list[CostItem]
    outbound_krw: int | None
    return_krw: int | None
    round_trip_krw: int | None                 # 요금 없는 구간이 있으면 None (판단 보류)
    pending: list[str] = Field(default_factory=list)

    @property
    def decided(self) -> bool:
        return self.round_trip_krw is not None


def _sum(items: list[CostItem]) -> int | None:
    return None if any(i.fare_krw is None for i in items) else sum(i.fare_krw for i in items)  # type: ignore[misc]


def one_way_return() -> ReturnChoice:
    return ReturnChoice(status=ReturnStatus.NOT_NEEDED, reasons=["편도로 계산해 귀가편은 정하지 않았습니다"])


def round_trip_cost(outbound: Service, access: CityLeg, egress: CityLeg,
                    ret: ReturnChoice, back_access: CityLeg | None, back_egress: CityLeg | None) -> RoundTripCost:
    """왕복 교통비 = 가는 편(시내 + 도시 간 + 시내) + 귀가편(시내 + 도시 간 + 시내). 지어내지 않는다 (FR-08).

    편도(NOT_NEEDED)면 귀가편 항목 없이 가는 편만 → round_trip_krw 는 '이번 이동 합계'(= 가는 편), return_krw 는 None.
    """
    out_items = [CostItem(label="가는 편 시내(집 → 출발역)", fare_krw=access.fare_krw),
                 CostItem(label=f"가는 편 {outbound.label()}", fare_krw=outbound.fare_krw),
                 CostItem(label="가는 편 시내(도착역 → 면접장)", fare_krw=egress.fare_krw)]
    if ret.status is ReturnStatus.NOT_NEEDED:
        pending = [f"{i.label} 요금을 확인하지 못했습니다" for i in out_items if i.fare_krw is None]
        out_sum = _sum(out_items)
        return RoundTripCost(items=out_items, outbound_krw=out_sum, return_krw=None, round_trip_krw=out_sum,
                             pending=pending)
    ret_label = f"귀가편 {ret.recommended.service.label()}" if ret.recommended else f"귀가편 ({ret.fare_basis})"
    back_items = [CostItem(label="귀가편 시내(면접장 → 역)", fare_krw=back_access.fare_krw),
                  CostItem(label=ret_label, fare_krw=ret.fare_krw),
                  CostItem(label="귀가편 시내(역 → 집)", fare_krw=back_egress.fare_krw)]
    items = out_items + back_items
    pending = [f"{i.label} 요금을 확인하지 못했습니다" for i in items if i.fare_krw is None]
    out_sum, back_sum = _sum(out_items), _sum(back_items)
    total = None if out_sum is None or back_sum is None else out_sum + back_sum
    return RoundTripCost(items=items, outbound_krw=out_sum, return_krw=back_sum, round_trip_krw=total, pending=pending)


# ---- 동선 타임라인 (환승 여유·대기 시간을 구간으로 보여 준다) ----

class SegmentKind(str, Enum):
    POINT = "point"    # 시각 표시 (집 출발, 면접 시작 …)
    MOVE = "move"      # 이동 (시내·도시 간)
    BUFFER = "buffer"  # 여유 시간 (환승 여유, 면접 전 여유)
    WAIT = "wait"      # 대기 (귀가편을 기다림)


class Segment(BaseModel):
    kind: SegmentKind
    label: str
    start_at: datetime
    end_at: datetime | None = None
    duration_min: int | None = None

    def view(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "label": self.label, "start_at": iso(self.start_at),
                "end_at": iso(self.end_at) if self.end_at else None, "duration_min": self.duration_min}


def _span(kind: SegmentKind, label: str, start: datetime, end: datetime) -> Segment:
    return Segment(kind=kind, label=label, start_at=start, end_at=end,
                   duration_min=int((end - start).total_seconds() // 60))


def outbound_timeline(chk: OutboundCheck, from_name: str = "출발역", to_name: str = "도착역",
                      home: str = "집", venue: str = "면접장") -> list[Segment]:
    """집 출발 → 시내 → 환승 여유 → 도시 간 → 환승 여유 → 시내 → 면접장 도착 → 면접 전 여유 → 면접 시작."""
    s, x = chk.service, minutes(chk.transfer_buffer_min)
    at_station = s.depart_at - x
    off_station = s.arrive_at + x
    if chk.venue_arrive_at <= chk.interview_start:
        before = _span(SegmentKind.BUFFER, f"면접 전 여유 (기준 {chk.arrival_buffer_min}분)",
                       chk.venue_arrive_at, chk.interview_start)
    else:  # 면접 시작 뒤에 도착 — 불충족 편을 보여 줄 때
        late = int((chk.venue_arrive_at - chk.interview_start).total_seconds() // 60)
        before = Segment(kind=SegmentKind.BUFFER, label=f"면접 시작보다 {late}분 늦게 도착",
                         start_at=chk.interview_start, duration_min=-late)
    return [
        Segment(kind=SegmentKind.POINT, label=f"{home} 출발", start_at=chk.home_depart_at),
        _span(SegmentKind.MOVE, f"시내 이동 ({home} → {from_name})", chk.home_depart_at, at_station),
        _span(SegmentKind.BUFFER, f"환승 여유 ({from_name})", at_station, s.depart_at),
        _span(SegmentKind.MOVE, f"{s.label()} ({from_name} → {to_name})", s.depart_at, s.arrive_at),
        _span(SegmentKind.BUFFER, f"환승 여유 ({to_name})", s.arrive_at, off_station),
        _span(SegmentKind.MOVE, f"시내 이동 ({to_name} → {venue})", off_station, chk.venue_arrive_at),
        Segment(kind=SegmentKind.POINT, label=f"{venue} 도착", start_at=chk.venue_arrive_at),
        before,
        Segment(kind=SegmentKind.POINT, label="면접 시작", start_at=chk.interview_start),
    ]


def return_timeline(rc: ReturnCheck, from_name: str = "출발역", to_name: str = "도착역",
                    home: str = "집", venue: str = "면접장") -> list[Segment]:
    """면접 종료 → 시내 → 환승 여유 → (대기) → 도시 간 → 환승 여유 → 시내 → 집 도착.

    from_name = 귀가편 출발역(면접 쪽), to_name = 귀가편 도착역(집 쪽).
    """
    s, x = rc.service, minutes(rc.transfer_buffer_min)
    at_station = rc.ready_at - x
    off_station = s.arrive_at + x
    segs = [
        Segment(kind=SegmentKind.POINT, label="면접 종료", start_at=rc.interview_end),
        _span(SegmentKind.MOVE, f"시내 이동 ({venue} → {from_name})", rc.interview_end, at_station),
        _span(SegmentKind.BUFFER, f"환승 여유 ({from_name})", at_station, rc.ready_at),
    ]
    if rc.wait_min > 0:
        segs.append(_span(SegmentKind.WAIT, f"귀가편 대기 ({from_name})", rc.ready_at, s.depart_at))
    segs += [
        _span(SegmentKind.MOVE, f"{s.label()} ({from_name} → {to_name})", s.depart_at, s.arrive_at),
        _span(SegmentKind.BUFFER, f"환승 여유 ({to_name})", s.arrive_at, off_station),
        _span(SegmentKind.MOVE, f"시내 이동 ({to_name} → {home})", off_station, rc.home_arrive_at),
        Segment(kind=SegmentKind.POINT, label=f"{home} 도착", start_at=rc.home_arrive_at),
    ]
    return segs
