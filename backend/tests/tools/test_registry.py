"""ToolRegistry (FR-01) — 등록 목록, 프롬프트 명세, invoke, StructuredTool 변환."""
from __future__ import annotations

import dataclasses

import pytest

from app.config import ToolMode, get_settings
from app.schemas.tool import ErrorCode, ToolResult
from app.tools.registry import ToolRegistry, ToolSpec, build_default_registry, default_registry
from app.tools.kakao import GeocodeInput

T_NAMES = ["search_intercity_routes", "get_timetable", "geocode_place", "search_city_route",
           "search_lodging_area", "search_interview_mails", "list_schedule"]
GANGNAM = {"lat": 37.4979, "lng": 127.0276}
SEOUL_STN = {"lat": 37.5547, "lng": 126.9707}


@pytest.fixture
def s():
    return dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY,
                               odsay_api_key="test-key", kakao_rest_api_key="test-key")


# ---- 등록 ----

def test_default_registry_has_t1_to_t6_and_calendar_lookup():
    assert default_registry.names() == T_NAMES
    assert "list_schedule" in default_registry                       # 기존 일정과의 충돌 알림용 [2026-11-20]
    assert "register_plan_to_calendar" not in default_registry       # 계획 일정 등록은 Agent 가 아니라 화면 버튼·API 가 부른다


def test_duplicate_name_rejected():
    reg = build_default_registry()
    with pytest.raises(ValueError):
        reg.register(reg.get("geocode_place"))


def test_every_spec_is_complete():
    for spec in default_registry.specs_for_prompt():
        assert len(spec["description"]) > 30
        assert spec["input_schema"]["type"] == "object"
        assert spec["output"]
        assert "INVALID_INPUT" in spec["errors"] and "UPSTREAM_ERROR" in spec["errors"]


def test_prompt_schema_uses_agent_names():
    specs = {s["name"]: s for s in default_registry.specs_for_prompt()}
    assert set(specs["search_city_route"]["input_schema"]["properties"]) == {"from", "to"}  # from_ 아님
    timetable = specs["get_timetable"]["input_schema"]
    assert set(timetable["required"]) == {"mode", "from_terminal_id", "to_terminal_id"}
    assert "AMBIGUOUS" in specs["geocode_place"]["errors"]
    assert "AMBIGUOUS" not in specs["search_city_route"]["errors"]
    assert "가는 편" in default_registry.prompt_text()  # 한글이 이스케이프되지 않음


# ---- invoke ----

def test_invoke_runs_tool(s):
    r = default_registry.invoke("geocode_place", {"query": "멀티캠퍼스 역삼"}, s)
    assert r.ok and r.data["places"][0]["address"] == "서울 강남구 테헤란로 212"


def test_invoke_accepts_from_alias(s):
    r = default_registry.invoke("search_city_route", {"from": SEOUL_STN, "to": GANGNAM}, s)
    assert r.ok and r.data["duration_min"] == 33


def test_invoke_passes_enum_and_date(s):
    r = default_registry.invoke("get_timetable", {"mode": "TRAIN", "from_terminal_id": 3300074,
                                                  "to_terminal_id": 3300333, "date": "2026-11-24"}, s)
    assert r.ok and len(r.data["services"]) == 42


@pytest.mark.parametrize(("name", "args"), [
    ("geocode_place", {}),                                            # 필수 인자 없음
    ("search_lodging_area", {"center": GANGNAM, "radius_m": 50000}),  # 범위 초과
    ("get_timetable", {"mode": "AIR", "from_terminal_id": 1, "to_terminal_id": 2}),
])
def test_invoke_invalid_args(s, name, args):
    r = default_registry.invoke(name, args, s)
    assert r.error.code is ErrorCode.INVALID_INPUT


def test_invoke_unknown_tool(s):
    r = default_registry.invoke("book_ticket", {"x": 1}, s)
    assert r.error.code is ErrorCode.INVALID_INPUT
    assert "book_ticket" in r.error.message


def test_invoke_ignores_settings_from_args(s):
    # 모델이 넘긴 인자에 settings 같은 내부 값이 섞여도 Tool 로 전달되지 않는다
    r = default_registry.invoke("geocode_place", {"query": "멀티캠퍼스 역삼", "settings": "x"}, s)
    assert r.ok


# ---- LangChain StructuredTool ----

def test_as_langchain_tools(s):
    tools = {t.name: t for t in default_registry.as_langchain_tools(s)}
    assert list(tools) == T_NAMES
    out = tools["search_city_route"].invoke({"from": SEOUL_STN, "to": GANGNAM})
    assert out["ok"] is True and out["data"]["duration_min"] == 33
    bad = tools["geocode_place"].invoke({"query": "스타벅스"})
    assert bad["ok"] is False and bad["error"]["code"] == "AMBIGUOUS"
    assert len(bad["error"]["details"]["candidates"]) >= 2


def test_custom_registry():
    reg = ToolRegistry()
    reg.register(ToolSpec(name="echo", description="테스트용 Tool 을 확인할 때 쓴다." * 3, input_model=GeocodeInput,
                          func=lambda query, settings=None: ToolResult.success({"echo": query}),
                          output="echo", errors=(ErrorCode.INVALID_INPUT,), source="test"))
    assert reg.invoke("echo", {"query": "a"}).data == {"echo": "a"}
