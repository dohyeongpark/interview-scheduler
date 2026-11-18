"""테스트 공통 설정.

- TOOL_MODE=replay 가 기본 (PLAN §3.1). 실호출이 일어나지 않게 한다.
- DB 는 테스트마다 임시 파일을 쓴다.
"""
from __future__ import annotations

import os

import pytest

os.environ["TOOL_MODE"] = "replay"


@pytest.fixture(autouse=True)
def _fresh_settings(tmp_path, monkeypatch):
    from app.agents.llm import get_llm
    from app.config import get_settings

    monkeypatch.setenv("TOOL_MODE", "replay")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    get_llm.cache_clear()
    yield
    get_settings.cache_clear()
    get_llm.cache_clear()


@pytest.fixture
def db(tmp_path):
    from app.db import connect, init_db

    path = init_db(tmp_path / "test.db")
    conn = connect(path)
    yield conn
    conn.close()
