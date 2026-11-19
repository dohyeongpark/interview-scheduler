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
