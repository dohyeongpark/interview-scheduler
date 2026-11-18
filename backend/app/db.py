"""SQLite 연결과 스키마 초기화.

    python -m app.db          # backend/ 에서 실행 → DB_PATH 에 파일 생성
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app.config import TZ, get_settings

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """성공하면 commit, 예외면 rollback 후 다시 던진다."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> Path:
    """스키마를 만들고 기본 설정 행(id=1)을 넣는다. 여러 번 불러도 안전하다."""
    path = db_path or get_settings().db_path
    with transaction(path) as conn:
        conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
        conn.execute("INSERT OR IGNORE INTO user_settings (id) VALUES (1)")
    return path


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 콘솔 기본 cp949
    print(f"DB 초기화: {init_db()}")
