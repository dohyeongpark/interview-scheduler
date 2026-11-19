"""EventBus (SPEC §6.1, FR-12).

- 동기 발행: publish() 가 돌아오면 모든 구독자가 처리를 마친 상태
- 구독자 예외는 버스가 삼킨다 → 메인 흐름에 영향 없음. 예외 내용(payload 포함 가능)은 남기지 않고 종류만 경고
- 메인 Agent 는 RunEmitter 로 발행만 하고 구독자를 모른다
- 구독자마다 payload 사본을 넘겨, 한 구독자가 고쳐도 다른 구독자·호출자에게 번지지 않음
"""
from __future__ import annotations

import copy
import logging
import threading
from collections.abc import Callable
from typing import Any

from app.events.models import Event, EventType, new_run_id, now_kst, to_json_value

log = logging.getLogger(__name__)

Subscriber = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._subs: list[Subscriber] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        """구독. 돌려준 함수를 부르면 구독 해제."""
        with self._lock:
            self._subs.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)
        return unsubscribe

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def publish(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event.model_copy(update={"payload": copy.deepcopy(event.payload)}))
            except Exception as e:  # noqa: BLE001 — 구독자 실패는 메인 흐름에 영향 없음
                log.warning("event subscriber %s failed: %s", getattr(fn, "__qualname__", fn), type(e).__name__)


class RunEmitter:
    """한 번의 실행(run) 동안 쓰는 발행기. seq 는 1부터 run 안에서 증가."""

    def __init__(self, bus: EventBus | None, session_id: str, run_id: str | None = None) -> None:
        self.bus = bus
        self.session_id = session_id
        self.run_id = run_id or new_run_id()
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, type_: EventType, node: str | None = None, **payload: Any) -> Event:
        with self._lock:
            self._seq += 1
            seq = self._seq
        ev = Event(session_id=self.session_id, run_id=self.run_id, seq=seq, ts=now_kst(), type=type_, node=node,
                   payload=to_json_value(payload))
        if self.bus is not None:
            self.bus.publish(ev)
        return ev

    # ---- 편의 메서드 (payload 키는 SPEC §6.1 표) ----

    def node_start(self, node: str, **payload: Any) -> Event:
        return self.emit(EventType.NODE_START, node, **payload)

    def node_end(self, node: str, **payload: Any) -> Event:
        return self.emit(EventType.NODE_END, node, **payload)

    def tool_call(self, node: str, tool: str, args: dict[str, Any], task_id: str | None = None) -> Event:
        return self.emit(EventType.TOOL_CALL, node, tool=tool, args=args, task_id=task_id)

    def tool_result(self, node: str, tool: str, ok: bool, duration_ms: int, cached: bool,
                    error_code: str | None = None, task_id: str | None = None) -> Event:
        return self.emit(EventType.TOOL_RESULT, node, tool=tool, ok=ok, error_code=error_code,
                         duration_ms=duration_ms, cached=cached, task_id=task_id)

    def llm_decision(self, node: str, decision: str, reason: str, **extra: Any) -> Event:
        return self.emit(EventType.LLM_DECISION, node, decision=decision, reason=reason, **extra)

    def replan(self, node: str, count: int, trigger: list[str] | str, strategy: str) -> Event:
        return self.emit(EventType.REPLAN, node, count=count, trigger=trigger, strategy=strategy)

    def error(self, node: str | None, code: str, message: str, **extra: Any) -> Event:
        return self.emit(EventType.ERROR, node, code=code, message=message, **extra)
