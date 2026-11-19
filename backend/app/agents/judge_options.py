"""동선 안 구성 (SPEC §5.3) + 예산 판정·숙박비 상한 (SPEC §5.2). LLM·네트워크를 쓰지 않는 순수 함수.

judge(routes, inp) → JudgeResult(options, excluded, satisfied, relax)

안
- SAME_DAY  : 당일 이동. 충족하는 경로 중 귀가편이 있는 경로 → 집 출발이 가장 늦은 경로 → 왕복이 싼 경로
- OVERNIGHT : 전날 이동 + 숙박. 전날 시간표가 있고 allow_overnight 가 False 가 아닐 때.
              전날 EVENING_ARRIVAL_BY 까지 면접장 근처 도착, 희망 출발 시각은 같은 시각(전날)에 적용.
              경로는 귀가편 있음 → 수단(열차 > 고속버스 > 시외버스) → 왕복이 싼 순 [결정 2026-11-18]
- BUDGET    : 고속·시외버스 경로에서 조건을 지키는 가장 싼 요금의 편(같은 요금이면 늦게 출발)과 가장 싼 귀가편.
              귀가편 있음 → 왕복이 싼 경로. 당일 안보다 싸지 않으면 만들지 않음

편도 (one_way) [결정 2026-11-19]: 귀가편을 고르지 않고(NOT_NEEDED) 비용·예산은 가는 편만. 순서·제외 규칙은 그대로
귀가편이 없는 안 (막차 이후) [결정]: 충족으로 두되 has_return=False 와 메모를 붙이고, 귀가편이 있는 안보다 뒤에 둔다.

예산 (왕복 기준 [결정])
- 선호 등급 안이 예산을 넘으면 바꾸지 않고, 같은 시각의 저렴한 등급 안(variant=CHEAPER_CLASS)을 함께 내놓아
  사용자가 고르게 한다 [결정]
- 왕복이 예산의 BUDGET_HARD_LIMIT_RATIO 배를 넘는 안은 제외한다 [결정]
- 숙박 포함: 숙박비 상한 = 예산 − 왕복 교통비. > 0 이면 "1박 N원 이하", ≤ 0 이면 초과. 숙박 실가격은 확인하지 않음
- 요금 없는 구간이 있으면 PENDING (판단 보류)
- 예산 초과만으로는 재계획하지 않는다 (SPEC §5.4) → satisfied 는 하드 제약만 본다

겹치는 일정 (FR-23): 안은 기존 일정이 없다고 보고 만든 뒤, schedule_events(L1 형식)와 겹치는 일정을
overlapping_events 에 붙여 보여 주기만 한다. 순서·재계획에 영향 없음, 조정은 사용자가 한다 [변경 2026-11-18].
판정 규칙은 judge_overlap. 캘린더 연결 전에는 빈 목록
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from app.agents.judge_rules import (Buffers, CityLeg, Constraints, OutboundCheck, OutboundChoice, ReturnChoice,
                                    ReturnStatus, RoundTripCost, Service, choose_outbound, choose_return,
                                    one_way_return, outbound_timeline, return_timeline, round_trip_cost, summarize)
from app.agents.judge_overlap import OverlappingEvent, find_overlapping_events, window_of_option
from app.agents.timeutil import TZ, iso, minutes, to_kst

EVENING_ARRIVAL_BY = time(21, 0)   # 전날 이동은 이 시각까지 면접장 근처 도착 [가정]
BUDGET_HARD_LIMIT_RATIO = 2        # 왕복이 예산의 2배를 넘는 안은 보여 주지 않음 [결정]
BUS_MODES = {"EXPRESS_BUS", "INTERCITY_BUS"}
MODE_RANK = {"TRAIN": 0, "EXPRESS_BUS": 1, "INTERCITY_BUS": 2}   # 전날 이동 경로 우선순위


class PlanKind(str, Enum):
    SAME_DAY = "SAME_DAY"
    OVERNIGHT = "OVERNIGHT"
    BUDGET = "BUDGET"


class Variant(str, Enum):
    CHEAPER_CLASS = "CHEAPER_CLASS"   # 같은 시각, 저렴한 등급 (예산 초과 안의 대안)


# ---- 입력 ----

class RouteData(BaseModel):
    """한 경로(도시 간 수단 + 터미널 쌍)의 Tool 결과 묶음."""
    mode: str
    from_name: str
    to_name: str
    access: CityLeg            # 집 → 출발역
    egress: CityLeg            # 도착역 → 면접장
    back_access: CityLeg | None = None   # 면접장 → 귀가 터미널 (T4 따로 호출). 편도면 None
    back_egress: CityLeg | None = None   # 귀가 도착역 → 집 (T4 따로 호출). 편도면 None
    outbound: list[Service]    # 면접 당일 가는 편
    inbound: list[Service] = Field(default_factory=list)   # 면접 당일 귀가편 (편도면 조회하지 않음)
    outbound_prev_day: list[Service] | None = None  # 전날 가는 편 (전날 이동 안)
    lodging_leg: CityLeg | None = None              # 숙소 → 면접장 (숙소를 정한 뒤)

    @property
    def label(self) -> str:
        return f"{self.mode} {self.from_name}→{self.to_name}"


class JudgeInput(BaseModel):
    interview_start: datetime
    interview_end: datetime | None = None
    constraints: Constraints = Field(default_factory=Constraints)
    buffers: Buffers = Field(default_factory=Buffers)
    budget_krw: int | None = Field(default=None, ge=0)   # 왕복 기준 (편도면 가는 편과 비교)
    one_way: bool = False                                # 편도: 귀가편을 계산하지 않음 [결정 2026-11-19]
    allow_overnight: bool | None = None                  # None = 정하지 않음(시도함), False = 제외
    lodging_area: dict[str, Any] | None = None           # T5 결과 (숙박 밀집 지역)
    schedule_events: list[dict[str, Any]] = Field(default_factory=list)   # L1 형식 기존 일정 (표시 전용, 연결 전에는 빈 목록)


# ---- 출력 ----

class BudgetStatus(str, Enum):
    WITHIN = "WITHIN"
    OVER = "OVER"
    PENDING = "PENDING"          # 요금 없는 구간이 있어 판단 보류
    NO_BUDGET = "NO_BUDGET"      # 예산을 정하지 않음


class BudgetVerdict(BaseModel):
    status: BudgetStatus
    budget_krw: int | None
    round_trip_krw: int | None
    lodging_cap_krw: int | None = None   # 숙박 포함 안만
    message: str


class RouteOption(BaseModel):
    option_id: str
    kind: PlanKind
    variant: Variant | None = None
    route: str
    mode: str
    outbound: OutboundCheck
    outbound_alternatives: list[OutboundCheck] = Field(default_factory=list)  # 앞 대안, 뒤 대안
    return_choice: ReturnChoice
    has_return: bool                       # 면접 당일 귀가편이 있는가 (종료 미확인은 있음으로 봄)
    cost: RoundTripCost
    budget: BudgetVerdict
    lodging_area: dict[str, Any] | None = None
    lodging_depart_by: datetime | None = None   # 전날 이동: 숙소에서 늦어도 이 시각에 출발
    notes: list[str] = Field(default_factory=list)
    overlapping_events: list[OverlappingEvent] = Field(default_factory=list)   # 겹치는 기존 일정 (표시 전용)
    timeline_outbound: list[dict[str, Any]] = Field(default_factory=list)
    timeline_return: list[dict[str, Any]] = Field(default_factory=list)

    def view(self) -> dict[str, Any]:
        """응답·이벤트용 요약."""
        ret = self.return_choice
        return {
            "option_id": self.option_id, "kind": self.kind.value,
            "variant": self.variant.value if self.variant else None, "route": self.route,
            "outbound": summarize(self.outbound),
            "outbound_alternatives": [summarize(a) for a in self.outbound_alternatives],
            "return": {"available": self.has_return, "status": ret.status.value,
                       "service": ret.recommended.service.label() if ret.recommended else None,
                       "home_arrive_at": iso(ret.recommended.home_arrive_at) if ret.recommended else None,
                       "fare_krw": ret.fare_krw, "fare_basis": ret.fare_basis, "reasons": ret.reasons},
            "cost": {"round_trip_krw": self.cost.round_trip_krw, "outbound_krw": self.cost.outbound_krw,
                     "return_krw": self.cost.return_krw, "pending": self.cost.pending},
            "budget": self.budget.model_dump(mode="json"),
            "lodging_depart_by": iso(self.lodging_depart_by) if self.lodging_depart_by else None,
            "notes": self.notes, "overlapping_events": [c.view() for c in self.overlapping_events],
            "timeline_outbound": self.timeline_outbound, "timeline_return": self.timeline_return,
        }


class Excluded(BaseModel):
    kind: PlanKind | None
    route: str | None
    reason: str


class JudgeResult(BaseModel):
    options: list[RouteOption]
    excluded: list[Excluded]
    satisfied: bool                       # 하드 제약을 지키는 안이 하나라도 있는가 (재계획 판단. 예산·겹치는 일정 제외)
    relax: list[str] = Field(default_factory=list)   # 완화 제안


# ---- 예산 ----

def budget_verdict(cost: RoundTripCost, budget_krw: int | None, with_lodging: bool,
                   one_way: bool = False) -> BudgetVerdict:
    """예산과 이번 이동 합계 비교. 편도면 가는 편만 예산과 비교한다 [결정 2026-11-19]."""
    rt = cost.round_trip_krw
    trip = "편도" if one_way else "왕복"
    if budget_krw is None:
        return BudgetVerdict(status=BudgetStatus.NO_BUDGET, budget_krw=None, round_trip_krw=rt,
                             message="예산을 정하지 않았습니다")
    if rt is None:
        return BudgetVerdict(status=BudgetStatus.PENDING, budget_krw=budget_krw, round_trip_krw=None,
                             message="요금을 확인하지 못한 구간이 있어 예산 판단을 보류합니다")
    if not with_lodging:
        ok = rt <= budget_krw
        return BudgetVerdict(status=BudgetStatus.WITHIN if ok else BudgetStatus.OVER, budget_krw=budget_krw,
                             round_trip_krw=rt,
                             message=f"{trip} {rt:,}원 / 예산 {budget_krw:,}원" + ("" if ok else f" ({rt - budget_krw:,}원 초과)"))
    cap = budget_krw - rt
    if cap > 0:
        return BudgetVerdict(status=BudgetStatus.WITHIN, budget_krw=budget_krw, round_trip_krw=rt, lodging_cap_krw=cap,
                             message=f"{trip} {rt:,}원 → 숙소는 1박 {cap:,}원 이하로 찾으세요")
    return BudgetVerdict(status=BudgetStatus.OVER, budget_krw=budget_krw, round_trip_krw=rt, lodging_cap_krw=cap,
                         message=f"{trip} 교통비 {rt:,}원만으로 예산 {budget_krw:,}원을 {-cap:,}원 넘어 숙박비를 쓸 수 없습니다")


def over_hard_limit(cost: RoundTripCost, budget_krw: int | None) -> bool:
    return budget_krw is not None and cost.round_trip_krw is not None \
        and cost.round_trip_krw > budget_krw * BUDGET_HARD_LIMIT_RATIO


# ---- 한 경로 평가 ----

class _Picked(BaseModel):
    outbound: OutboundChoice
    ret: ReturnChoice
    cost: RoundTripCost
    cheap: bool

    @property
    def has_return(self) -> bool:
        return self.ret.status is not ReturnStatus.NO_SERVICE

    @property
    def rt(self) -> int:
        return self.cost.round_trip_krw if self.cost.round_trip_krw is not None else 10**9


def _pick(route: RouteData, services: list[Service], start: datetime, inp: JudgeInput,
          constraints: Constraints, cheap: bool = False) -> _Picked | None:
    """가는 편·귀가편을 고르고 왕복 비용을 계산한다. cheap 이면 같은 시각의 저렴한 등급 우선."""
    c = constraints.model_copy(update={"prefer_cheap": cheap or constraints.prefer_cheap})
    out = choose_outbound(services, route.access, route.egress, start, inp.buffers, c)
    if out.recommended is None:
        return None
    ret = one_way_return() if inp.one_way else choose_return(
        route.inbound, route.back_access, route.back_egress, inp.interview_end,  # type: ignore[arg-type]
        outbound=out.recommended.service, buffers=inp.buffers, prefer_cheap=c.prefer_cheap)
    cost = round_trip_cost(out.recommended.service, route.access, route.egress, ret,
                           route.back_access, route.back_egress)
    return _Picked(outbound=out, ret=ret, cost=cost, cheap=c.prefer_cheap)


def _cheaper_variant(route: RouteData, services: list[Service], start: datetime, inp: JudgeInput,
                     constraints: Constraints, base: _Picked, with_lodging: bool) -> _Picked | None:
    """선호 등급 안이 예산을 넘을 때, 같은 시각의 저렴한 등급 안. 실제로 더 쌀 때만."""
    if inp.budget_krw is None or base.cheap or base.cost.round_trip_krw is None:
        return None
    if budget_verdict(base.cost, inp.budget_krw, with_lodging, inp.one_way).status is not BudgetStatus.OVER:
        return None
    cheaper = _pick(route, services, start, inp, constraints, cheap=True)
    if cheaper is None or cheaper.cost.round_trip_krw is None or cheaper.rt >= base.rt:
        return None
    return cheaper


def _option(kind: PlanKind, route: RouteData, picked: _Picked, inp: JudgeInput, notes: list[str],
            lodging_depart_by: datetime | None = None, variant: Variant | None = None) -> RouteOption:
    with_lodging = kind is PlanKind.OVERNIGHT
    out = picked.outbound
    alts = [a for a in (out.earlier, out.later) if a is not None]
    notes = list(notes)
    if not picked.has_return:
        notes.insert(0, "귀가편이 없는 동선입니다 (면접 당일 귀가 불가)")
        notes.extend(picked.ret.reasons)
    if variant is Variant.CHEAPER_CLASS:
        notes.append("예산에 맞추려고 같은 시각의 저렴한 등급으로 바꾼 안입니다")
    rc = picked.ret.recommended
    timeline_out = outbound_timeline(out.recommended, route.from_name, route.to_name,  # type: ignore[arg-type]
                                     venue="면접장 근처(숙소)" if with_lodging else "면접장")
    if with_lodging:
        timeline_out = timeline_out[:-2]  # 전날 도착까지만 (도착 기준이 면접이 아니라 전날 저녁)
    option_id = f"{kind.value}:{route.mode}:{route.from_name}->{route.to_name}"
    if variant:
        option_id += f":{variant.value}"
    return RouteOption(
        option_id=option_id, kind=kind, variant=variant, route=route.label, mode=route.mode,
        outbound=out.recommended, outbound_alternatives=alts,  # type: ignore[arg-type]
        return_choice=picked.ret, has_return=picked.has_return, cost=picked.cost,
        budget=budget_verdict(picked.cost, inp.budget_krw, with_lodging, inp.one_way),
        lodging_area=inp.lodging_area if with_lodging else None,
        lodging_depart_by=lodging_depart_by, notes=notes,
        timeline_outbound=[g.view() for g in timeline_out],
        timeline_return=[g.view() for g in return_timeline(rc, route.to_name, route.from_name)] if rc else [],
    )


def _with_variant(kind: PlanKind, route: RouteData, picked: _Picked, services: list[Service], start: datetime,
                  inp: JudgeInput, constraints: Constraints, notes: list[str],
                  lodging_depart_by: datetime | None = None) -> list[RouteOption]:
    """선호 등급 안 + (예산 초과면) 저렴한 등급 안."""
    with_lodging = kind is PlanKind.OVERNIGHT
    opts = [_option(kind, route, picked, inp, notes, lodging_depart_by)]
    cheaper = _cheaper_variant(route, services, start, inp, constraints, picked, with_lodging)
    if cheaper is not None:
        opts.append(_option(kind, route, cheaper, inp, notes, lodging_depart_by, Variant.CHEAPER_CLASS))
    return opts


# ---- 안 만들기 ----

def _same_day(routes: list[RouteData], inp: JudgeInput, excluded: list[Excluded],
              misses: list[OutboundChoice]) -> list[RouteOption]:
    picked: list[tuple[RouteData, _Picked]] = []
    for r in routes:
        if not r.outbound:
            excluded.append(Excluded(kind=PlanKind.SAME_DAY, route=r.label, reason="면접 당일 운행하는 편이 없습니다"))
            continue
        p = _pick(r, r.outbound, inp.interview_start, inp, inp.constraints)
        if p is None:
            miss = choose_outbound(r.outbound, r.access, r.egress, inp.interview_start, inp.buffers, inp.constraints)
            misses.append(miss)
            reason = (miss.fastest_allowed.reasons[0] if miss.fastest_allowed and miss.fastest_allowed.reasons
                      else "조건을 지키는 편이 없습니다")
            excluded.append(Excluded(kind=PlanKind.SAME_DAY, route=r.label, reason=f"당일 이동 불가 — {reason}"))
            continue
        picked.append((r, p))
    if not picked:
        return []
    r, p = max(picked, key=lambda rp: (rp[1].has_return, rp[1].outbound.recommended.home_depart_at,  # type: ignore[union-attr]
                                       -rp[1].rt))
    return _with_variant(PlanKind.SAME_DAY, r, p, r.outbound, inp.interview_start, inp, inp.constraints, [])


def _overnight(routes: list[RouteData], inp: JudgeInput, excluded: list[Excluded]) -> list[RouteOption]:
    if inp.allow_overnight is False:
        excluded.append(Excluded(kind=PlanKind.OVERNIGHT, route=None, reason="전날 이동은 사용자 조건으로 제외했습니다"))
        return []
    start = to_kst(inp.interview_start)
    prev = start.date() - timedelta(days=1)
    evening = datetime.combine(prev, EVENING_ARRIVAL_BY, tzinfo=TZ)
    pseudo_start = evening + minutes(inp.buffers.arrival_min)   # 도착 기준 = 전날 21:00 이 되도록
    c = inp.constraints
    if c.earliest_departure is not None:  # 희망 출발 시각은 같은 시각(전날)에 적용
        e = to_kst(c.earliest_departure)
        c = c.model_copy(update={"earliest_departure": datetime.combine(prev, e.time(), tzinfo=TZ)})

    candidates: list[tuple[RouteData, _Picked]] = []
    for r in routes:
        if r.outbound_prev_day is None:
            continue   # 전날 시간표를 조회하지 않음 (재계획에서 추가될 수 있음)
        if not r.outbound_prev_day:
            excluded.append(Excluded(kind=PlanKind.OVERNIGHT, route=r.label, reason=f"{prev:%m/%d} 운행하는 편이 없습니다"))
            continue
        p = _pick(r, r.outbound_prev_day, pseudo_start, inp, c)
        if p is None:
            excluded.append(Excluded(kind=PlanKind.OVERNIGHT, route=r.label,
                                     reason=f"{prev:%m/%d} {EVENING_ARRIVAL_BY:%H:%M}까지 도착하는 편이 없습니다"))
            continue
        candidates.append((r, p))
    if not candidates:
        return []

    r, p = min(candidates, key=lambda rp: (not rp[1].has_return, MODE_RANK.get(rp[0].mode, 9), rp[1].rt))
    notes = [f"{prev:%m/%d} 이동 후 면접장 근처에서 1박"]
    if c.earliest_departure is not None:
        notes.append(f"희망 출발 시각({c.earliest_departure:%H:%M} 이후)은 전날 출발에도 같은 시각으로 적용했습니다")
    depart_by = None
    if r.lodging_leg is not None:
        depart_by = start - minutes(inp.buffers.arrival_min) - minutes(r.lodging_leg.duration_min)
        notes.append(f"면접 당일 숙소에서 늦어도 {depart_by:%H:%M}에 출발하세요")
    else:
        notes.append("숙소 → 면접장 이동 시간은 숙소를 정한 뒤 확인합니다")
    return _with_variant(PlanKind.OVERNIGHT, r, p, r.outbound_prev_day, pseudo_start, inp, c,  # type: ignore[arg-type]
                         notes, depart_by)


def _fares(services: list[Service]) -> list[int]:
    return sorted({s.fare_krw for s in services if s.fare_krw is not None})


def _pick_cheapest(route: RouteData, inp: JudgeInput) -> _Picked | None:
    """저가형: 조건을 지키는 편 중 가장 싼 요금의 편 (같은 요금이면 늦게 출발하는 편), 귀가편도 가장 싼 요금 우선."""
    c = inp.constraints.model_copy(update={"prefer_cheap": True})
    out = None
    for fare in _fares(route.outbound):
        out = choose_outbound([s for s in route.outbound if s.fare_krw == fare], route.access, route.egress,
                              inp.interview_start, inp.buffers, c)
        if out.recommended is not None:
            break
    if out is None or out.recommended is None:
        return None

    ret = one_way_return() if inp.one_way else None
    for fare in [] if inp.one_way else _fares(route.inbound):
        ret = choose_return([s for s in route.inbound if s.fare_krw == fare], route.back_access, route.back_egress,
                            inp.interview_end, outbound=out.recommended.service, buffers=inp.buffers, prefer_cheap=True)
        if ret.status is not ReturnStatus.NO_SERVICE:
            break
    if not inp.one_way and (ret is None or ret.status is ReturnStatus.NO_SERVICE):  # 요금으로 거른 결과가 없으면 전체에서
        ret = choose_return(route.inbound, route.back_access, route.back_egress, inp.interview_end,
                            outbound=out.recommended.service, buffers=inp.buffers, prefer_cheap=True)
    cost = round_trip_cost(out.recommended.service, route.access, route.egress, ret,
                           route.back_access, route.back_egress)
    return _Picked(outbound=out, ret=ret, cost=cost, cheap=True)


def _budget(routes: list[RouteData], inp: JudgeInput, same_day: RouteOption | None) -> list[RouteOption]:
    candidates = []
    for r in routes:
        if r.mode not in BUS_MODES or not r.outbound:
            continue
        p = _pick_cheapest(r, inp)
        if p is not None and p.cost.round_trip_krw is not None:
            candidates.append((r, p))
    if not candidates:
        return []
    r, p = min(candidates, key=lambda rp: (not rp[1].has_return, rp[1].rt))
    if same_day is not None and same_day.cost.round_trip_krw is not None and p.rt >= same_day.cost.round_trip_krw:
        return []  # 당일 안보다 싸지 않으면 저가형 의미 없음
    return [_option(PlanKind.BUDGET, r, p, inp, ["고속·시외버스에서 조건을 지키는 가장 싼 편을 골랐습니다"])]


def _relax(misses: list[OutboundChoice], inp: JudgeInput) -> list[str]:
    out: list[str] = []
    earlier = [m.needs_earlier_departure for m in misses if m.needs_earlier_departure]
    if earlier:
        best = max(earlier, key=lambda k: k.home_depart_at)
        out.append(f"출발을 {best.home_depart_at:%H:%M}로 당기면 당일 이동이 가능합니다 ({best.service.label()})")
    fastest = [m.fastest_allowed for m in misses if m.fastest_allowed]
    if fastest and inp.constraints.earliest_departure is not None:
        f = min(fastest, key=lambda k: k.venue_arrive_at)
        out.append(f"희망 출발 시각을 지키면 가장 빨라도 {f.venue_arrive_at:%H:%M}에 도착합니다 "
                   f"(도착 기준 {f.deadline:%H:%M})")
    if inp.allow_overnight is False:
        out.append("전날 이동을 허용하면 전날 출발 안을 찾아볼 수 있습니다")
    return out


def judge(routes: list[RouteData], inp: JudgeInput) -> JudgeResult:
    excluded: list[Excluded] = []
    misses: list[OutboundChoice] = []

    same_day = _same_day(routes, inp, excluded, misses)
    overnight = _overnight(routes, inp, excluded)
    budget = _budget(routes, inp, same_day[0] if same_day else None)
    built = same_day + overnight + budget
    satisfied = bool(built)   # 하드 제약만 본다 (예산 제외는 재계획 사유가 아님)
    for o in built:   # 겹치는 일정은 표시만 (판정·순서에 쓰지 않음)
        o.overlapping_events = find_overlapping_events(
            window_of_option(o, inp.interview_start, inp.interview_end), inp.schedule_events)

    options: list[RouteOption] = []
    for o in built:
        if over_hard_limit(o.cost, inp.budget_krw):
            excluded.append(Excluded(kind=o.kind, route=o.route,
                                     reason=f"왕복 {o.cost.round_trip_krw:,}원이 예산 {inp.budget_krw:,}원의 "
                                            f"{BUDGET_HARD_LIMIT_RATIO}배를 넘습니다"))
        else:
            options.append(o)
    options.sort(key=lambda o: not o.has_return)  # 귀가편이 있는 안을 앞에 (안정 정렬)

    relax = [] if satisfied else _relax(misses, inp)
    if satisfied and not options:
        cheapest = min((o.cost.round_trip_krw for o in built if o.cost.round_trip_krw is not None), default=None)
        if cheapest is not None:
            need = -(-cheapest // BUDGET_HARD_LIMIT_RATIO)  # 올림
            relax.append(f"모든 안이 예산의 {BUDGET_HARD_LIMIT_RATIO}배를 넘습니다 (가장 싼 안 왕복 {cheapest:,}원). "
                         f"예산을 {need:,}원 이상으로 늘리면 확인할 수 있습니다")
    return JudgeResult(options=options, excluded=excluded, satisfied=satisfied, relax=relax)
