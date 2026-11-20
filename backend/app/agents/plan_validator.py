"""plan 노드 LLM 출력 검증 (SPEC §5.1 "plan 노드 검증 규칙"). LLM·네트워크를 쓰지 않는다.

- 등록되지 않은 Tool, role 과 맞지 않는 Tool → 작업을 버리고 사유를 남김 (llm_decision "거부된 작업")
- 상태 참조({{interview.date}} 등)를 풀 수 없음 → 실행하지 않고 되묻기 (missing)
- fixed_args (면접 날짜·장소·출발지): role 마다 상태 값으로 고정. LLM 이 다른 값을 줘도 바꾸지 않음 (교정 기록)
- 모르는 인자 이름은 버림, 필수 인자가 없으면 작업을 버림, 리터럴만 있는 작업은 입력 모델로 미리 검사
- 참조한 작업은 depends_on 에 자동 추가, 모르는 작업 참조·순환 의존 → 버림, 버린 작업에 기댄 작업도 버림
- 전날 이동을 사용자가 막았으면(allow_overnight=False) 전날 시간표·숙박 작업은 버림
- 편도(trip_type=ONE_WAY)면 귀가 작업(inbound_timetable, back_access, back_egress)은 버림 [결정 2026-11-19]
- 첫 계획에서는 전날 시간표·숙박 작업을 버림 (SPEC §5.4: 전날 이동은 재계획 ③에서 추가). 사용자가 전날 이동을
  명시적으로 허용했으면(allow_overnight=True) 첫 계획에서도 둔다 [결정 2026-11-19]
결과는 의존 순서로 정렬한다.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.config import TZ
from app.schemas.tasks import RETURN_ROLES, ROLE_TOOL, STATE_REFS, Task, TaskListOutput, is_one_way, literal, parse_ref
from app.tools.base import validation_message

MAX_TASKS = 20
STATE_ROOTS = {"interview", "origin"}
OVERNIGHT_ROLES = {"outbound_prev_timetable", "lodging_area"}

# role → {인자: 상태 참조}  (사용자 조건으로 채우는 인자, SPEC §5.1 fixed_args)
FIXED_BY_ROLE: dict[str, dict[str, str]] = {
    "venue_geocode": {"query": "interview.place"},
    "origin_geocode": {"query": "origin.place"},
    "outbound_timetable": {"date": "interview.date"},
    "inbound_timetable": {"date": "interview.date"},
    "outbound_prev_timetable": {"date": "interview.prev_date"},
}

STREET_RE = re.compile(r"(로|길)\s*\d|\d+번길|\d+(-\d+)?\s*(번지)?$")   # 도로명·지번이 있는 주소


def place_query(iv: dict[str, Any]) -> str | None:
    """면접 장소 검색어. 주소가 '대구 동구'처럼 지역뿐이면 이름과 합쳐 쓴다 (주소만 쓰면 이름이 버려져 구청 근처로 잡힘, 2026-11-20)."""
    addr, name = (iv.get("address") or "").strip(), (iv.get("location_name") or "").strip()
    if addr and name and not STREET_RE.search(addr) and name not in addr:
        return f"{addr} {name}"
    return addr or name or None


MISSING_BY_REF = {"interview.date": "interview_time", "interview.prev_date": "interview_time",
                  "interview.window_from": "interview_time", "interview.window_to": "interview_time",
                  "interview.place": "interview_location", "interview.coords": "interview_location",
                  "origin.place": "origin", "origin.coords": "origin"}


class Rejected(BaseModel):
    task_id: str
    tool: str | None = None
    reason: str


class Validated(BaseModel):
    tasks: list[Task] = Field(default_factory=list)
    rejected: list[Rejected] = Field(default_factory=list)
    corrections: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)


# ---- 상태 참조 ----

def state_values(state: dict[str, Any]) -> dict[str, Any]:
    """풀 수 있는 상태 참조 값. 값이 없으면 키가 없다."""
    out: dict[str, Any] = {}
    iv = state.get("interview") or {}
    if iv.get("start_at"):
        day = datetime.fromisoformat(iv["start_at"]).astimezone(TZ).date()
        out["interview.date"] = day.isoformat()
        out["interview.prev_date"] = (day - timedelta(days=1)).isoformat()
        # 기존 일정을 볼 범위: 전날 0시(전날 이동) ~ 다음 날 06시(늦은 귀가). 한국 시간
        out["interview.window_from"] = f"{(day - timedelta(days=1)).isoformat()}T00:00:00+09:00"
        out["interview.window_to"] = f"{(day + timedelta(days=1)).isoformat()}T06:00:00+09:00"
    place = place_query(iv)
    if place:
        out["interview.place"] = place
    if iv.get("lat") is not None and iv.get("lng") is not None:
        out["interview.coords"] = {"lat": iv["lat"], "lng": iv["lng"]}
    org = state.get("origin") or {}
    if org.get("query"):
        out["origin.place"] = org["query"]
    if org.get("lat") is not None and org.get("lng") is not None:
        out["origin.coords"] = {"lat": org["lat"], "lng": org["lng"]}
    return out


def _arg_names(spec: Any) -> tuple[dict[str, str], set[str]]:
    """입력 모델의 (받는 이름 → 정식 이름) 과 필수 인자(정식 이름)."""
    names: dict[str, str] = {}
    required: set[str] = set()
    for fname, f in spec.input_model.model_fields.items():
        key = f.alias or fname
        names[key] = key
        names[fname] = key
        if f.is_required():
            required.add(key)
    return names, required


# ---- 검증 ----

def validate_tasks(out: TaskListOutput, state: dict[str, Any], registry: Any,
                   previous: list[Task] | None = None, replan: bool | None = None) -> Validated:
    res = Validated()
    values = state_values(state)
    prev_ids = {t.task_id for t in previous or []}
    allow_overnight = (state.get("constraints") or {}).get("allow_overnight")
    one_way = is_one_way(state.get("constraints"))
    if replan is None:
        replan = bool(previous) and bool(state.get("replan_requested"))
    missing: list[str] = []
    seen: set[str] = set(prev_ids)
    drafts: list[Task] = []

    def reject(task_id: str, tool: str | None, reason: str) -> None:
        res.rejected.append(Rejected(task_id=task_id, tool=tool, reason=reason))

    for i, t in enumerate(out.tasks):
        if i >= MAX_TASKS:
            reject(t.task_id, t.tool, f"작업이 {MAX_TASKS}개를 넘어 버림")
            continue
        spec = registry.get(t.tool) if registry is not None else None
        if spec is None:
            reject(t.task_id, t.tool, f"등록되지 않은 Tool: {t.tool}")
            continue
        if t.task_id in seen:
            reject(t.task_id, t.tool, "작업 ID 중복")
            continue
        expected_tool = ROLE_TOOL.get(t.role)
        if expected_tool is not None and expected_tool != t.tool:
            reject(t.task_id, t.tool, f"role {t.role} 은 {expected_tool} 로만 할 수 있음")
            continue
        if t.role in RETURN_ROLES and one_way:
            reject(t.task_id, t.tool, "편도로 계산하므로 귀가 작업은 버림")
            continue
        if t.role in OVERNIGHT_ROLES and allow_overnight is False:
            reject(t.task_id, t.tool, "전날 이동은 사용자 조건으로 제외")
            continue
        if t.role in OVERNIGHT_ROLES and not replan and allow_overnight is not True:
            reject(t.task_id, t.tool, "전날 이동은 당일 이동이 불가할 때 재계획에서 추가 (SPEC §5.4)")
            continue
        seen.add(t.task_id)

        names, required = _arg_names(spec)
        args: dict[str, Any] = {}
        for pair in t.args:
            key = names.get(pair.name)
            if key is None:
                res.corrections.append(f"{t.task_id}: 모르는 인자 {pair.name} 를 버림")
                continue
            args[key] = literal(pair.value)

        # fixed_args: role 이 정한 인자는 상태 값으로 고정
        fixed: dict[str, Any] = {}
        for key, ref in FIXED_BY_ROLE.get(t.role, {}).items():
            given = args.get(key)
            if ref not in values:
                missing.append(MISSING_BY_REF[ref])
                continue
            if given is not None and given not in (values[ref], "{{" + ref + "}}"):
                res.corrections.append(f"{t.task_id}: {key} 를 사용자 조건 값으로 고정 ({given!r} → {values[ref]!r})")
            args[key] = fixed[key] = values[ref]

        # 상태 참조 풀기
        unresolved = False
        for key, v in list(args.items()):
            r = parse_ref(v)
            if r and r[0] in STATE_ROOTS:
                name = ".".join([r[0], *r[1]])
                if name not in STATE_REFS or name not in values:
                    missing.append(MISSING_BY_REF.get(name, "interview_location"))
                    unresolved = True
                    continue
                args[key] = values[name]
                fixed.setdefault(key, values[name])
        if unresolved:
            reject(t.task_id, t.tool, "상태에서 채울 수 없는 인자가 있어 되묻기로 전환")
            continue

        lacking = sorted(required - set(args))
        if lacking:
            reject(t.task_id, t.tool, f"필수 인자 없음: {', '.join(lacking)}")
            continue

        # 리터럴만 있으면 지금 입력 모델로 검사
        refs = [parse_ref(v) for v in args.values()]
        if not any(refs) and not t.for_each:
            try:
                spec.input_model.model_validate(args)
            except ValidationError as e:
                reject(t.task_id, t.tool, f"인자 형식 오류: {validation_message(e)}")
                continue

        deps = set(t.depends_on)
        for r in refs:
            if r and r[0] != "item":
                deps.add(r[0])
        if t.for_each:
            fr = parse_ref(t.for_each)
            if not fr or fr[0] in STATE_ROOTS or fr[0] == "item":
                reject(t.task_id, t.tool, "for_each 는 앞 작업 결과 목록 참조여야 함")
                continue
            deps.add(fr[0])
        elif any(r and r[0] == "item" for r in refs):
            reject(t.task_id, t.tool, "for_each 없이 {{item...}} 참조를 씀")
            continue
        drafts.append(Task(task_id=t.task_id, tool=t.tool, role=t.role, args=args, fixed_args=fixed,
                           for_each=t.for_each.strip() if t.for_each else None, depends_on=sorted(deps),
                           purpose=t.purpose))

    # 의존성: 모르는 작업 참조 → 버림, 버린 작업에 기댄 작업도 버림 (고정점까지)
    known = {t.task_id for t in drafts} | prev_ids
    alive = {t.task_id: t for t in drafts}
    changed = True
    while changed:
        changed = False
        for t in list(alive.values()):
            bad = [d for d in t.depends_on if d not in known or (d not in prev_ids and d not in alive)]
            if bad:
                reason = (f"알 수 없는 작업 참조: {', '.join(bad)}" if any(d not in known for d in bad)
                          else f"앞 작업이 거부됨: {', '.join(bad)}")
                reject(t.task_id, t.tool, reason)
                del alive[t.task_id]
                changed = True

    ordered, cyclic = _topo(list(alive.values()), prev_ids)
    for t in cyclic:
        reject(t.task_id, t.tool, "순환 의존")
    res.tasks = ordered
    res.missing = sorted(set(missing))
    return res


def _topo(tasks: list[Task], done: set[str]) -> tuple[list[Task], list[Task]]:
    """의존 순서 정렬 (입력 순서 유지). 순환에 걸린 작업은 두 번째로 돌려준다."""
    remaining = list(tasks)
    ready_ids = set(done)
    ordered: list[Task] = []
    progress = True
    while remaining and progress:
        progress = False
        for t in list(remaining):
            if all(d in ready_ids for d in t.depends_on):
                ordered.append(t)
                ready_ids.add(t.task_id)
                remaining.remove(t)
                progress = True
    return ordered, remaining
