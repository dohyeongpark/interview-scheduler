"""Tool 레지스트리 (FR-01).

Tool 마다 이름·"언제 쓰는지" 설명·입력 스키마·출력 요약·실패 코드를 등록한다.
- specs_for_prompt()   : plan 노드 프롬프트에 넣을 명세 (FR-06)
- invoke(name, args)   : execute 노드가 이름과 인자로 실행. 등록 안 된 이름·잘못된 인자도 ToolResult 로 답함
- as_langchain_tools() : langchain_core StructuredTool 목록

기본 레지스트리에는 T1~T6 과 캘린더 조회 L1(list_schedule)을 등록한다 — 기존 일정과의 충돌 알림용 [2026-11-20].
계획 일정 등록 L2(register_plan_to_calendar)는 Agent 가 아니라 화면 버튼·API 가 부른다.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.schemas.tool import ErrorCode, ToolResult
from app.tools import gmail, kakao, odsay, schedule
from app.tools.base import validation_message

E = ErrorCode
COMMON_ERRORS = (E.INVALID_INPUT, E.MISSING_API_KEY, E.AUTH_FAILED, E.RATE_LIMITED, E.UPSTREAM_ERROR, E.TIMEOUT)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str                      # Agent 에게 보이는 "언제 쓰는지" (SPEC §4.3)
    input_model: type[BaseModel]
    func: Callable[..., ToolResult]       # 입력 모델의 필드 이름(파이썬 이름)을 인자로 받는다
    output: str                           # 출력 요약
    errors: tuple[ErrorCode, ...]         # 이 Tool 이 낼 수 있는 실패 코드
    source: str                           # 외부 API 출처 (NFR-07)

    def prompt_spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_model.model_json_schema(by_alias=True),
            "output": self.output,
            "errors": [e.value for e in self.errors],
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"이미 등록된 Tool: {spec.name}")
        self._specs[spec.name] = spec

    def names(self) -> list[str]:
        return list(self._specs)

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def __contains__(self, name: str) -> bool:
        return name in self._specs

    def specs_for_prompt(self) -> list[dict[str, Any]]:
        return [s.prompt_spec() for s in self._specs.values()]

    def prompt_text(self) -> str:
        """plan 노드 시스템 프롬프트용 JSON 문자열."""
        return json.dumps(self.specs_for_prompt(), ensure_ascii=False, indent=2)

    def invoke(self, name: str, args: dict[str, Any] | None = None, settings: Settings | None = None) -> ToolResult:
        spec = self._specs.get(name)
        if spec is None:
            return ToolResult.failure(E.INVALID_INPUT, f"등록되지 않은 Tool 입니다: {name}")
        try:
            model = spec.input_model.model_validate(args or {})
        except ValidationError as e:
            return ToolResult.failure(E.INVALID_INPUT, validation_message(e))
        kwargs = {k: getattr(model, k) for k in type(model).model_fields}  # 중첩 모델은 객체 그대로
        return spec.func(**kwargs, settings=settings)

    def as_langchain_tools(self, settings: Settings | None = None) -> list[Any]:
        from langchain_core.tools import StructuredTool

        def runner(name: str) -> Callable[..., dict[str, Any]]:
            def run(**kwargs: Any) -> dict[str, Any]:
                return self.invoke(name, kwargs, settings).model_dump(mode="json", exclude_none=True)
            return run

        return [
            StructuredTool.from_function(func=runner(spec.name), name=spec.name, description=spec.description,
                                         args_schema=spec.input_model)
            for spec in self._specs.values()
        ]


# ---- 기본 레지스트리 (T1~T6) ----

T_SPECS = [
    ToolSpec(
        name="search_intercity_routes",
        description="출발 도시와 면접 도시가 다를 때, 어떤 도시 간 수단(열차/고속버스/시외버스)과 역·터미널 쌍이 있는지 "
                    "처음 확인할 때 쓴다. 귀가편은 같은 터미널 쌍을 뒤집어 get_timetable 에 넘기며 이 Tool 을 다시 부르지 않는다.",
        input_model=odsay.IntercityInput, func=odsay.search_intercity_routes,
        output="same_city, candidates[] {mode, train_type, from_terminal{id,name,lat,lng}, to_terminal, duration_min, "
               "base_fare_krw, access_estimate_min, egress_estimate_min, rank_minutes}, excluded[] {kind, reason}",
        errors=(*COMMON_ERRORS, E.NO_RESULT, E.NO_SERVICE), source="ODsay searchPubTransPathT",
    ),
    ToolSpec(
        name="get_timetable",
        description="도시 간 수단이 정해진 뒤, 가는 편과 귀가편의 실제 출발·도착 시각과 요금을 확인해 여유 시간과 예산을 "
                    "판단해야 할 때 쓴다. date 는 면접 날짜(전날 이동이면 전날)를 넣는다.",
        input_model=odsay.TimetableInput, func=odsay.get_timetable,
        output="mode, date, from_terminal, to_terminal, services[] {service_no, train_or_bus_type, depart_at, arrive_at, "
               "fare_krw|null, seat_class}, no_fare_count. meta.basis 에 시간표 기준(요일·금요일 기준 버스)",
        errors=(*COMMON_ERRORS, E.NO_RESULT, E.NO_SERVICE), source="ODsay trainServiceTime / searchInterBusSchedule",
    ),
    ToolSpec(
        name="geocode_place",
        description="면접 장소·출발지·숙소 주소를 좌표로 바꿔야 할 때 쓴다. 결과가 여러 곳이면(AMBIGUOUS) 후보를 보여 주고 "
                    "사용자에게 되물어야 한다.",
        input_model=kakao.GeocodeInput, func=kakao.geocode_place,
        output="places[] {name, address, lat, lng, place_url}, source(address|keyword). AMBIGUOUS 면 error.details.candidates",
        errors=(*COMMON_ERRORS, E.NO_RESULT, E.AMBIGUOUS), source="카카오 로컬 주소·키워드 검색",
    ),
    ToolSpec(
        name="search_city_route",
        description="출발지→출발 터미널, 도착 터미널→면접장(또는 숙소), 귀가 때 면접장→터미널, 터미널→집처럼 도시 안 이동 "
                    "시간이 필요할 때 쓴다. 귀가 방향도 따로 호출한다(가는 방향 결과를 뒤집어 쓰지 않음).",
        input_model=odsay.CityRouteInput, func=odsay.search_city_route,
        output="duration_min, transfers, fare_krw, legs[] {mode, name, duration_min}. 700m 이내면 도보 추정(meta.basis)",
        errors=(*COMMON_ERRORS, E.NO_RESULT), source="ODsay searchPubTransPathT",
    ),
    ToolSpec(
        name="search_lodging_area",
        description="전날 이동 + 숙박 안을 만들 때, 면접장이나 도착 터미널 근처에 숙소가 모여 있는지 확인할 때 쓴다. "
                    "가격은 주지 않는다.",
        input_model=kakao.LodgingInput, func=kakao.search_lodging_area,
        output="count, radius_m, samples[] {name, address, place_url, distance_m}",
        errors=(*COMMON_ERRORS, E.NO_RESULT), source="카카오 로컬 카테고리 검색(AD5 숙박)",
    ),
    ToolSpec(
        name="search_interview_mails",
        description="사용자가 메일함에서 면접 안내를 찾아 달라고 하거나, 붙여넣은 내용 없이 메일 기준으로 계획을 짜 달라고 "
                    "할 때 쓴다.",
        input_model=gmail.MailSearchInput, func=gmail.search_interview_mails,
        output="query, mails[] {message_id, thread_id, subject, sender, received_at, body_excerpt, processed}",
        errors=(*COMMON_ERRORS, E.NO_RESULT), source="Gmail API users.messages",
    ),
    ToolSpec(
        name="list_schedule",
        description="면접 전후에 사용자의 기존 일정이 이동 시간과 겹치는지 보려고 캘린더를 확인할 때 쓴다. 동선 계산(PLAN_ROUTE·ADJUST)에서 "
                    "면접 전날 0시부터 다음 날 06시까지를 조회한다. 실패해도 동선 안내는 계속한다.",
        input_model=schedule.ListScheduleInput, func=schedule.list_schedule,
        output="events[] {title, start_at, end_at, all_day, created_by_agent}",
        errors=COMMON_ERRORS, source="Google Calendar API events.list (SCHEDULE_BACKEND=google) 또는 로컬 일정",
    ),
]


def build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for spec in T_SPECS:
        reg.register(spec)
    return reg


default_registry = build_default_registry()
