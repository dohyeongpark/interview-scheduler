"""실행 로그 조회·삭제 (FR-14). 쓰기는 로깅 Agent 만 한다. 수정은 DB 트리거가 막는다."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db import connect


def list_session_logs(session_id: str, run_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    """세션(선택: run) 로그를 발생 순서대로."""
    sql = "SELECT session_id, run_id, seq, ts, type, node, payload FROM execution_logs WHERE session_id = ?"
    params: list[Any] = [session_id]
    if run_id is not None:
        sql += " AND run_id = ?"
        params.append(run_id)
    sql += " ORDER BY id"   # INSERT 순서 = 발생 순서 (run 사이도 시간 순)
    conn = connect(db_path or get_settings().db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [{**{k: r[k] for k in r.keys() if k != "payload"}, "payload": json.loads(r["payload"])} for r in rows]


def delete_session_logs(session_id: str, db_path: Path | None = None) -> int:
    """세션 단위 삭제 (FR-14). 지운 행 수."""
    conn = connect(db_path or get_settings().db_path)
    try:
        n = conn.execute("DELETE FROM execution_logs WHERE session_id = ?", (session_id,)).rowcount
        conn.commit()
    finally:
        conn.close()
    return n
