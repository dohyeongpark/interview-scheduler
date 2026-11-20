"""plan 노드의 작업 목록 (SPEC §5.1 task_list).

LLM 출력(TaskListOutput)은 strict json_schema 에 맞춰 인자를 [{name, value}] 목록으로 받는다.
value 는 JSON 리터럴("120000", "\"TRAIN\"") 이거나 참조 "{{...}}" 문자열이다.

참조 (값 전체가 참조일 때만 인정)
- {{interview.date}} {{interview.prev_date}} {{interview.place}} {{interview.coords}}
  {{origin.place}} {{origin.coords}}                      → 상태 값. 검증기가 바로 풀어 fixed_args 에 넣는다
- {{<task_id>.<경로>}}  예) {{t_home.places.0}}            → 앞 작업 결과 data 안의 값. execute 가 푼다
- {{item.<경로>}}       예) {{item.from_terminal.id}}       → for_each 로 펼친 원소. execute 가 푼다
role 은 judge 가 결과를 어느 자리에 쓸지 정한다 (예: access = 집 → 출발 터미널).
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

Role = Literal[
    "venue_geocode",            # 면접장 좌표 (geocode_place)
    "origin_geocode",           # 출발지 좌표 (geocode_place)
    "routes",                   # 도시 간 후보 (search_intercity_routes)
    "outbound_timetable",       # 면접 당일 가는 편 (get_timetable, 후보별)
    "inbound_timetable",        # 면접 당일 귀가편 (get_timetable, 터미널 뒤집기)
    "outbound_prev_timetable",  # 전날 가는 편 (get_timetable, 전날 이동 안)
    "access",                   # 집 → 출발 터미널 (search_city_route)
    "egress",                   # 도착 터미널 → 면접장
    "back_access",              # 면접장 → 귀가 터미널
    "back_egress",              # 귀가 도착 터미널 → 집
    "city_out",                 # 같은 도시: 집 → 면접장 시내 경로 (search_city_route)
    "city_back",                # 같은 도시: 면접장 → 집
    "schedule",                 # 면접 전후 기존 일정 (list_schedule) — 선택 정보: 실패해도 동선 안내는 계속
    "lodging_area",             # 면접장 근처 숙박 밀집 (search_lodging_area)
    "mails",                    # 면접 메일 검색 (search_interview_mails)
    "fact",                     # 사실 질문용 조회 (FACT_QUERY)
]

RETURN_ROLES = frozenset({"inbound_timetable", "back_access", "back_egress", "city_back"})   # 편도면 만들지 않는 귀가 작업


def is_one_way(constraints: dict[str, Any] | None) -> bool:
    """trip_type 이 ONE_WAY 일 때만 편도. 말하지 않았거나 지웠으면(None) 왕복 [결정 2026-11-19]."""
    return (constraints or {}).get("trip_type") == "ONE_WAY"


ROLE_TOOL: dict[str, str] = {
    "venue_geocode": "geocode_place", "origin_geocode": "geocode_place", "routes": "search_intercity_routes",
    "outbound_timetable": "get_timetable", "inbound_timetable": "get_timetable",
    "outbound_prev_timetable": "get_timetable", "access": "search_city_route", "egress": "search_city_route",
    "back_access": "search_city_route", "back_egress": "search_city_route",
    "city_out": "search_city_route", "city_back": "search_city_route",
    "lodging_area": "search_lodging_area", "mails": "search_interview_mails", "schedule": "list_schedule",
}   # fact 는 어느 Tool 이든 가능

OPTIONAL_ROLES = frozenset({"schedule"})   # 실패해도 blocking 오류로 올리지 않는 선택 정보 (동선 안내가 우선)

STATE_REFS = ("interview.date", "interview.prev_date", "interview.place", "interview.coords",
              "interview.window_from", "interview.window_to", "origin.place", "origin.coords")

REF_RE = re.compile(r"^\{\{\s*([A-Za-z_][\w]*)((?:\.[\w]+)*)\s*\}\}$")


def parse_ref(value: Any) -> tuple[str, list[str]] | None:
    """'{{t_home.places.0}}' → ('t_home', ['places', '0']). 참조가 아니면 None."""
    if not isinstance(value, str):
        return None
    m = REF_RE.match(value.strip())
    if not m:
        return None
    return m.group(1), [p for p in m.group(2).split(".") if p]


def ref_text(root: str, path: list[str]) -> str:
    return "{{" + ".".join([root, *path]) + "}}"


# ---- LLM 출력 ----

class ArgPair(BaseModel):
    name: str = Field(description="Tool 입력 필드 이름 (input_schema 의 키, 예: from, to, date)")
    value: str = Field(description='JSON 리터럴(예: "120000", "\\"TRAIN\\"") 또는 참조(예: "{{t_home.places.0}}")')


class TaskOut(BaseModel):
    task_id: str = Field(description="작업 ID. 영문·숫자·밑줄 (예: t_venue)")
    tool: str = Field(description="Tool 이름 (명세에 있는 것만)")
    role: Role = Field(description="결과를 쓸 자리")
    args: list[ArgPair]
    for_each: str | None = Field(description="앞 작업 결과의 목록 참조 (예: {{t_routes.candidates}}). 원소는 {{item...}}")
    depends_on: list[str] = Field(description="먼저 끝나야 하는 작업 ID")
    purpose: str = Field(description="이 작업이 왜 필요한지 한 줄")


class TaskListOutput(BaseModel):
    tasks: list[TaskOut]
    plan_reason: str = Field(description="이 작업 목록을 고른 이유")
    strategy: str | None = Field(description="재계획일 때 쓴 방법 (권장 순서 중 무엇). 첫 계획이면 null")


# ---- 검증을 통과한 작업 ----

class Task(BaseModel):
    task_id: str
    tool: str
    role: str
    args: dict[str, Any]                       # 리터럴 또는 작업·item 참조 문자열
    fixed_args: dict[str, Any] = Field(default_factory=dict)   # 상태에서 채운 사용자 조건 (재계획에서도 그대로)
    for_each: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    purpose: str = ""

    def view(self) -> dict[str, Any]:
        return self.model_dump()


def literal(value: str) -> Any:
    """ArgPair.value → 파이썬 값. 참조면 문자열 그대로, JSON 이 아니면 문자열."""
    if parse_ref(value):
        return value.strip()
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
