"""처리한 메일 기록 (mail_records). Gmail 본문은 저장하지 않는다 — ID·스레드·받은 시각·분류만."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db import connect, now_iso


def record_mail(message_id: str, thread_id: str, received_at: str, notice_type: str | None, *,
                processed: bool = True, db_path: Path | None = None) -> None:
    conn = connect(db_path or get_settings().db_path)
    try:
        conn.execute("INSERT INTO mail_records (message_id, thread_id, received_at, notice_type, processed_at)"
                     " VALUES (?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET notice_type = excluded.notice_type,"
                     " processed_at = excluded.processed_at",
                     (message_id, thread_id, received_at, notice_type, now_iso() if processed else None))
        conn.commit()
    finally:
        conn.close()


def get_mail(message_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = connect(db_path or get_settings().db_path)
    try:
        r = conn.execute("SELECT * FROM mail_records WHERE message_id = ?", (message_id,)).fetchone()
    finally:
        conn.close()
    return dict(r) if r else None
