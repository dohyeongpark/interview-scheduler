"""사용자 설정 (단일 사용자, id=1). analyze 가 출발지 기본값·예산·도착 여유를 읽는다."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db import connect


def get_user_settings(db_path: Path | None = None) -> dict[str, Any] | None:
    conn = connect(db_path or get_settings().db_path)
    try:
        row = conn.execute("SELECT * FROM user_settings WHERE id = 1").fetchone()
    except Exception:  # noqa: BLE001 — 스키마가 없으면 설정 없음으로 본다
        return None
    finally:
        conn.close()
    return dict(row) if row else None


def home_origin(db_path: Path | None = None) -> dict[str, Any] | None:
    """설정된 집 주소 → 출발지. 없으면 None."""
    s = get_user_settings(db_path)
    if not s or not s.get("home_address"):
        return None
    origin: dict[str, Any] = {"query": s["home_address"], "source": "settings"}
    if s.get("home_lat") is not None and s.get("home_lng") is not None:
        origin.update(lat=s["home_lat"], lng=s["home_lng"])
    return origin


EDITABLE = {"home_address", "home_lat", "home_lng", "budget_krw", "arrival_buffer_min", "transfer_buffer_min"}


def update_user_settings(fields: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    """허용한 열만 고친다. 범위 검사(도착 여유 30~60분)는 DB CHECK 가 한 번 더 막는다."""
    bad = set(fields) - EDITABLE
    if bad:
        raise ValueError(f"수정할 수 없는 항목: {', '.join(sorted(bad))}")
    if fields:
        conn = connect(db_path or get_settings().db_path)
        try:
            conn.execute("INSERT OR IGNORE INTO user_settings (id) VALUES (1)")
            conn.execute(f"UPDATE user_settings SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = 1",
                         tuple(fields.values()))
            conn.commit()
        finally:
            conn.close()
    return get_user_settings(db_path) or {}


def set_google_connection(status: str, issued_at: str | None, db_path: Path | None = None) -> dict[str, Any]:
    """웹 콜백만 쓴다 — PUT /api/settings 로는 바꿀 수 없다 (EDITABLE 밖)."""
    conn = connect(db_path or get_settings().db_path)
    try:
        conn.execute("INSERT OR IGNORE INTO user_settings (id) VALUES (1)")
        conn.execute("UPDATE user_settings SET google_status = ?, google_token_issued_at = ? WHERE id = 1",
                     (status, issued_at))
        conn.commit()
    finally:
        conn.close()
    return get_user_settings(db_path) or {}
