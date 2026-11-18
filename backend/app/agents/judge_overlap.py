"""겹침 판정 (SPEC §2.5, §5.2 충족 조건, FR-15·FR-23). LLM·네트워크를 쓰지 않는 순수 함수.

이동 구간(TravelWindow)
- 시작 = 집 출발 (전날 이동이면 전날 집 출발)
- 끝   = 집 도착. 귀가편이 없거나 시각을 정하지 않았으면 면접 종료, 종료도 모르면 면접 시작 (SPEC §2.5)

1) 계획 간 겹침 (FR-15): 이동 구간 전체([시작, 끝))가 겹치는 다른 계획. 저장은 막지 않고 목록만 돌려준다.
2) 겹치는 일정 (FR-23): L1 형식 일정 중 아래 구간과 겹치는 것. 한 일정은 앞 구간에서 한 번만 센다
   - 가는 길: [집 출발, 면접 시작)
   - 귀갓길: [면접 종료, 집 도착)   — 종료 미확인·귀가편 없음이면 판정 안 함 (SPEC §5.2)
   - 면접 시간: [면접 시작, 면접 종료) (종료 미확인이면 시작 시각에 걸친 일정)
     캘린더에 넣어 둔 그 면접일 수도, 다른 일정일 수도 있음
   판정에는 쓰지 않고 안 옆에 목록으로 보여 준다. 조정은 사용자가 한다 [변경 2026-11-18]
   종일 일정과 에이전트가 만든 일정(예매 알림·이동 일정)은 제외한다. 다른 계획과의 겹침은 1) 에서 본다 [가정]
   캘린더 연결 전에는 빈 목록을 넘긴다 (docs/PLAN.md §1)
"""
from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, Iterable

from pydantic import BaseModel

from app.agents.timeutil import iso, overlaps, to_kst

if TYPE_CHECKING:
    from app.agents.judge_options import RouteOption
    from app.schemas.plan import TravelPlan


class Phase(str, Enum):
    OUTBOUND = "OUTBOUND"   # 가는 길 (집 출발 ~ 면접 시작)
    RETURN = "RETURN"       # 귀갓길 (면접 종료 ~ 집 도착)
    INTERVIEW = "INTERVIEW"  # 면접 시간


PHASE_LABEL = {Phase.OUTBOUND: "가는 길", Phase.RETURN: "귀갓길", Phase.INTERVIEW: "면접 시간"}


class TravelWindow(BaseModel):
    start_at: datetime                      # 집 출발
    end_at: datetime                        # 집 도착 (없으면 면접 종료 또는 시작)
    interview_start: datetime
    interview_end: datetime | None = None
    return_arrive_at: datetime | None = None   # 귀가편 집 도착 (있을 때만)
    plan_id: int | None = None
    label: str | None = None                # 예: 회사명

    def phases(self) -> list[tuple[Phase, datetime, datetime]]:
        out = [(Phase.OUTBOUND, self.start_at, self.interview_start)]
        if self.interview_end is not None and self.return_arrive_at is not None:
            out.append((Phase.RETURN, self.interview_end, self.return_arrive_at))
        # 종료 미확인이면 시작 시각에 걸친 일정만 (1분 구간)
        out.append((Phase.INTERVIEW, self.interview_start, self.interview_end or self.interview_start + timedelta(minutes=1)))
        return [(p, s, e) for p, s, e in out if s < e]


def _window(start_at: datetime, interview_start: datetime, interview_end: datetime | None,
            return_arrive_at: datetime | None, **extra: Any) -> TravelWindow:
    start_at, interview_start = to_kst(start_at), to_kst(interview_start)
    interview_end = to_kst(interview_end) if interview_end else None
    return_arrive_at = to_kst(return_arrive_at) if return_arrive_at else None
    end_at = return_arrive_at or interview_end or interview_start
    return TravelWindow(start_at=start_at, end_at=max(end_at, start_at), interview_start=interview_start,
                        interview_end=interview_end, return_arrive_at=return_arrive_at, **extra)


def window_of_option(option: "RouteOption", interview_start: datetime,
                     interview_end: datetime | None) -> TravelWindow:
    rc = option.return_choice.recommended
    return _window(option.outbound.home_depart_at, interview_start, interview_end,
                   rc.home_arrive_at if rc else None)


def window_of_plan(plan: "TravelPlan") -> TravelWindow | None:
    """저장된 계획의 이동 구간. 면접 시작 시각을 모르면 None (판정하지 않음)."""
    iv = plan.interview
    if iv.start_at is None:
        return None
    return _window(plan.outbound_depart_at, iv.start_at, iv.end_at, plan.return_arrive_at,
                   plan_id=plan.id, label=iv.company)


# ---- 1) 계획 간 겹침 ----

class PlanOverlap(BaseModel):
    plan_id: int | None
    label: str | None
    start_at: datetime
    end_at: datetime
    overlap_start: datetime
    overlap_end: datetime

    def view(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "label": self.label, "start_at": iso(self.start_at),
                "end_at": iso(self.end_at), "overlap_start": iso(self.overlap_start),
                "overlap_end": iso(self.overlap_end),
                "message": f"{self.label or '다른 면접'} 이동 계획({self.start_at:%m/%d %H:%M}~{self.end_at:%H:%M})과 "
                           f"{self.overlap_start:%H:%M}~{self.overlap_end:%H:%M} 겹칩니다"}


def find_plan_overlaps(window: TravelWindow, others: Iterable[TravelWindow]) -> list[PlanOverlap]:
    """이동 구간이 겹치는 다른 계획 (자기 자신 plan_id 는 제외). 시작 시각 순."""
    out = []
    for o in others:
        if window.plan_id is not None and o.plan_id == window.plan_id:
            continue
        if overlaps(window.start_at, window.end_at, o.start_at, o.end_at):
            out.append(PlanOverlap(plan_id=o.plan_id, label=o.label, start_at=o.start_at, end_at=o.end_at,
                                   overlap_start=max(window.start_at, o.start_at),
                                   overlap_end=min(window.end_at, o.end_at)))
    return sorted(out, key=lambda p: p.start_at)


# ---- 2) 겹치는 일정 ----

class OverlappingEvent(BaseModel):
    title: str
    start_at: datetime
    end_at: datetime
    phase: Phase

    @property
    def while_moving(self) -> bool:
        """이동 중(가는 길·귀갓길)에 겹치는가. 면접 시간 겹침은 그 면접 일정일 수 있다."""
        return self.phase is not Phase.INTERVIEW

    def view(self) -> dict[str, Any]:
        msg = f"{PHASE_LABEL[self.phase]}에 겹치는 일정: '{self.title}' {self.start_at:%H:%M}~{self.end_at:%H:%M}"
        return {"title": self.title, "start_at": iso(self.start_at), "end_at": iso(self.end_at),
                "phase": self.phase.value, "while_moving": self.while_moving, "message": msg}


def _event_time(ev: dict[str, Any], key: str) -> datetime:
    v = ev[key]
    return to_kst(v if isinstance(v, datetime) else datetime.fromisoformat(v))


def find_overlapping_events(window: TravelWindow, events: Iterable[dict[str, Any]]) -> list[OverlappingEvent]:
    """L1 형식 일정({title, start_at, end_at, all_day, created_by_agent}) 중 이동 구간과 겹치는 것."""
    out = []
    phases = window.phases()
    for ev in events:
        if ev.get("all_day") or ev.get("created_by_agent"):
            continue
        s, e = _event_time(ev, "start_at"), _event_time(ev, "end_at")
        for phase, ps, pe in phases:
            if overlaps(s, e, ps, pe):
                out.append(OverlappingEvent(title=ev.get("title") or "(제목 없음)", start_at=s, end_at=e, phase=phase))
                break   # 한 일정은 한 번만 (앞 구간 우선 → 이동 중 겹침이 면접 시간 겹침보다 먼저)
    return sorted(out, key=lambda c: c.start_at)
