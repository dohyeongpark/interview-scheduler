"""로깅 서브 Agent (SPEC §6.2, FR-13). LLM 을 부르지 않는다.

- EventBus 를 구독해, 받는 즉시 execution_logs 에 한 행씩 INSERT (세션·run 안에서 seq 순)
- 저장 실패는 무시하고 대화는 계속한다. 경고에는 예외 종류만 남긴다 (payload 노출 방지)
- 같은 (run_id, seq) 가 다시 오면 무시 (INSERT OR IGNORE)
- payload 가 MAX_PAYLOAD_BYTES 를 넘으면 키 목록과 크기만 저장
- 메인 Agent 는 이 클래스를 모른다. 앱 시작 시 attach(bus) 로 붙인다
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from app.config import get_settings
from app.db import connect
from app.events import Event, EventBus

log = logging.getLogger(__name__)

MAX_PAYLOAD_BYTES = 64 * 1024

INSERT_SQL = ("INSERT OR IGNORE INTO execution_logs (session_id, run_id, seq, ts, type, node, payload) "
              "VALUES (?, ?, ?, ?, ?, ?, ?)")


def payload_json(event: Event) -> str:
    text = json.dumps(event.payload, ensure_ascii=False)
    if len(text.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
        return text
    return json.dumps({"truncated": True, "bytes": len(text.encode("utf-8")), "keys": sorted(event.payload)},
                      ensure_ascii=False)


class LoggingAgent:
    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self.saved = 0
        self.failed = 0

    @property
    def db_path(self) -> Path:
        return self._db_path or get_settings().db_path

    def attach(self, bus: EventBus) -> Callable[[], None]:
        """버스에 구독. 돌려준 함수로 해제."""
        return bus.subscribe(self.handle)

    def handle(self, event: Event) -> None:
        r = event.record()
        try:
            with self._lock:   # SQLite 쓰기를 한 줄로 (FastAPI 스레드풀에서 동시에 올 수 있음)
                conn = connect(self.db_path)
                try:
                    conn.execute(INSERT_SQL, (r["session_id"], r["run_id"], r["seq"], r["ts"], r["type"], r["node"],
                                              payload_json(event)))
                    conn.commit()
                finally:
                    conn.close()
            self.saved += 1
        except (sqlite3.Error, OSError, TypeError, ValueError) as e:
            self.failed += 1
            log.warning("execution log save failed: %s", type(e).__name__)
