"""EventBus·이벤트 모델 (SPEC §6.1, FR-12)."""
from __future__ import annotations

import logging
from datetime import date, datetime
from enum import Enum

import pytest
from pydantic import BaseModel, ValidationError

from app.events import Event, EventBus, EventType, RunEmitter, new_run_id, new_session_id
from app.events.models import to_json_value


def collect(bus: EventBus) -> list[Event]:
    got: list[Event] = []
    bus.subscribe(got.append)
    return got


def test_publish_is_sync_and_seq_increases():
    bus = EventBus()
    got = collect(bus)
    em = RunEmitter(bus, "s_1")
    em.node_start("analyze")
    em.node_end("analyze", intent="PLAN_ROUTE", notice_type=None, reason="동선 질문")
    assert [e.seq for e in got] == [1, 2]                       # publish 가 돌아오면 이미 받음
    assert [e.type for e in got] == [EventType.NODE_START, EventType.NODE_END]
    assert got[1].payload == {"intent": "PLAN_ROUTE", "notice_type": None, "reason": "동선 질문"}
    assert {e.run_id for e in got} == {em.run_id} and em.run_id.startswith("r_")


def test_separate_runs_have_own_seq():
    bus = EventBus()
    got = collect(bus)
    a, b = RunEmitter(bus, "s_1"), RunEmitter(bus, "s_1")
    a.node_start("analyze"); b.node_start("analyze"); a.node_end("analyze")
    assert [(e.run_id == a.run_id, e.seq) for e in got] == [(True, 1), (False, 1), (True, 2)]


def test_subscriber_exception_is_isolated(caplog):
    bus = EventBus()

    def broken(_e):
        raise RuntimeError("secret payload in message")

    bus.subscribe(broken)
    got = collect(bus)
    with caplog.at_level(logging.WARNING):
        ev = RunEmitter(bus, "s_1").error("execute", "TIMEOUT", "응답 지연")   # 예외가 밖으로 나오지 않음
    assert ev.seq == 1 and len(got) == 1                        # 뒤 구독자도 받음
    assert "RuntimeError" in caplog.text and "secret payload" not in caplog.text


def test_no_subscriber_or_no_bus_still_returns_event():
    assert RunEmitter(EventBus(), "s_1").node_start("plan").seq == 1
    assert RunEmitter(None, "s_1").node_start("plan").seq == 1   # 버스 없이도 동작 (로깅 미구독 확인용)


def test_unsubscribe():
    bus = EventBus()
    got: list[Event] = []
    off = bus.subscribe(got.append)
    em = RunEmitter(bus, "s_1")
    em.node_start("a"); off(); off(); em.node_start("b")
    assert [e.node for e in got] == ["a"] and bus.subscriber_count == 0


def test_subscribers_get_independent_payload_copies():
    bus = EventBus()

    def mutate(e):
        e.payload["args"]["date"] = "changed"

    bus.subscribe(mutate)
    got = collect(bus)
    ev = RunEmitter(bus, "s_1").tool_call("execute", "get_timetable", {"date": "2026-11-24"}, task_id="t2")
    assert got[0].payload["args"]["date"] == "2026-11-24" and ev.payload["args"]["date"] == "2026-11-24"


def test_event_is_frozen():
    ev = RunEmitter(None, "s_1").node_start("plan")
    with pytest.raises(ValidationError):
        ev.seq = 5  # type: ignore[misc]


def test_payload_keys_follow_spec():
    got = collect(bus := EventBus())
    em = RunEmitter(bus, "s_1")
    em.tool_call("execute", "geocode_place", {"query": "반월당역"}, task_id="t1")
    em.tool_result("execute", "geocode_place", ok=False, duration_ms=12, cached=True, error_code="AMBIGUOUS", task_id="t1")
    em.llm_decision("plan", "거부된 작업", "등록되지 않은 Tool", task_id="t9")
    em.replan("judge", count=1, trigger=["당일 이동 불가"], strategy="전날 이동 안 추가")
    assert got[0].payload == {"tool": "geocode_place", "args": {"query": "반월당역"}, "task_id": "t1"}
    assert got[1].payload == {"tool": "geocode_place", "ok": False, "error_code": "AMBIGUOUS", "duration_ms": 12,
                              "cached": True, "task_id": "t1"}
    assert got[2].payload["decision"] == "거부된 작업" and got[2].payload["task_id"] == "t9"
    assert got[3].type is EventType.REPLAN and got[3].payload["count"] == 1


# ---- payload 정리 ----

class Mode(str, Enum):
    TRAIN = "TRAIN"


class M(BaseModel):
    at: datetime
    mode: Mode


def test_json_values():
    v = to_json_value({"at": datetime(2026, 11, 24, 14, 0), "d": date(2026, 11, 24), "mode": Mode.TRAIN,
                       "m": M(at=datetime.fromisoformat("2026-11-24T05:00:00+00:00"), mode=Mode.TRAIN),
                       "t": (1, 2), "x": object.__new__(type("X", (), {"__str__": lambda s: "X!"}))})
    assert v["at"] == "2026-11-24T14:00:00+09:00"               # naive → KST
    assert v["d"] == "2026-11-24" and v["mode"] == "TRAIN" and v["t"] == [1, 2] and v["x"] == "X!"
    assert v["m"]["mode"] == "TRAIN" and v["m"]["at"].startswith("2026-11-24T05:00:00")


def test_secrets_masked_and_mail_body_omitted():
    v = to_json_value({"args": {"api_key": "KEYVALUE", "Authorization": "Bearer KEYVALUE", "query": "강남"},
                       "mails": [{"subject": "면접 안내", "body_excerpt": "안녕하세요 " * 20}],
                       "body": 123})
    assert v["args"] == {"api_key": "***", "Authorization": "***", "query": "강남"}
    assert v["mails"][0]["body_excerpt"] == "<본문 120자 생략>" and v["mails"][0]["subject"] == "면접 안내"
    assert v["body"] == 123                                    # 문자열이 아니면 그대로
    assert "KEYVALUE" not in str(v)


def test_record_shape_and_ids():
    ev = RunEmitter(None, new_session_id()).node_end("judge", satisfied=True)
    r = ev.record()
    assert set(r) == {"session_id", "run_id", "seq", "ts", "type", "node", "payload"}
    assert r["type"] == "node_end" and r["session_id"].startswith("s_") and r["ts"].endswith("+09:00")
    assert new_run_id() != new_run_id()
