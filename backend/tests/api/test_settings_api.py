"""/api/settings, /api/auth/google/status. 토큰은 임시 폴더의 가짜 파일만 쓴다 (실제 secrets/ 를 읽지 않음)."""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.settings import google_status
from app.config import TZ
from app.integrations.google_auth import SCOPES
from app.main import create_app
from app.repositories.settings import update_user_settings
from app.schemas.tool import ErrorCode, ToolResult
from tests.agents.test_agent_e2e import agent_for


def setup(**settings_over):
    agent, _ = agent_for({})
    if settings_over:
        agent.settings = dataclasses.replace(agent.settings, **settings_over)
    return TestClient(create_app(agent.settings, agent=agent, validate=False)), agent


def test_get_and_put_settings_with_geocode():
    c, _ = setup()
    with c:
        assert c.get("/api/settings").json()["settings"]["arrival_buffer_min"] == 45      # 기본값
        r = c.put("/api/settings", json={"home_address": "반월당역", "budget_krw": 120000, "arrival_buffer_min": 50})
        s = r.json()["settings"]
        assert r.status_code == 200 and r.json()["warnings"] == []
        assert s["home_address"] == "반월당역" and s["home_lat"] and s["home_lng"]        # 녹화 T3 로 좌표
        assert s["budget_krw"] == 120000 and s["arrival_buffer_min"] == 50
        r = c.put("/api/settings", json={"budget_krw": None})
        assert r.json()["settings"]["budget_krw"] is None and r.json()["settings"]["home_lat"] == s["home_lat"]
        r = c.put("/api/settings", json={"home_address": None})
        assert r.status_code == 200
        assert r.json()["settings"]["home_address"] is None and r.json()["settings"]["home_lat"] is None and r.json()["settings"]["home_lng"] is None


def test_home_origin_used_by_agent():
    from app.repositories.settings import home_origin
    c, agent = setup()
    with c:
        c.put("/api/settings", json={"home_address": "반월당역"})
    o = home_origin(agent.settings.db_path)
    assert o["query"] == "반월당역" and o["lat"] and o["source"] == "settings"         # analyze 출발지 기본값


def test_ambiguous_address_returns_candidates_without_saving():
    c, agent = setup()
    cands = [{"name": "멀티캠퍼스 역삼", "address": "서울 강남구 테헤란로 212", "lat": 37.50, "lng": 127.04},
             {"name": "멀티캠퍼스 선릉", "address": "서울 강남구 선릉로 428", "lat": 37.50, "lng": 127.05}]

    class Reg:
        def invoke(self, name, args, settings=None):
            return ToolResult.failure(ErrorCode.AMBIGUOUS, "여러 곳", {"candidates": cands})
    agent.registry = Reg()
    with c:
        r = c.put("/api/settings", json={"home_address": "멀티캠퍼스"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "AMBIGUOUS_ADDRESS"
        assert [x["name"] for x in r.json()["error"]["candidates"]] == ["멀티캠퍼스 역삼", "멀티캠퍼스 선릉"]
        assert c.get("/api/settings").json()["settings"]["home_address"] is None        # 저장 안 함
        r = c.put("/api/settings", json={"home_address": "서울 강남구 테헤란로 212", "home_lat": 37.50, "home_lng": 127.04})
        assert r.json()["settings"]["home_lat"] == 37.50                                 # 고른 후보 좌표로 저장


def test_geocode_failure_saves_address_with_warning():
    c, _ = setup(kakao_rest_api_key="")
    with c:
        r = c.put("/api/settings", json={"home_address": "반월당역"})
    assert r.status_code == 200 and r.json()["settings"]["home_lat"] is None
    assert "좌표를 찾지 못해" in r.json()["warnings"][0]


@pytest.mark.parametrize("body", [{"arrival_buffer_min": 90}, {"transfer_buffer_min": -1}, {"budget_krw": -5},
                                  {"google_status": "CONNECTED"}, {"home_lat": 37.5}, {}])
def test_settings_validation(body):
    c, _ = setup()
    with c:
        r = c.put("/api/settings", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_INPUT"


# ---- Google 상태 ----

def token(tmp_path, scopes=SCOPES, refresh="r"):
    p = tmp_path / "token.json"
    p.write_text(json.dumps({"token": "ACCESSVALUE", "refresh_token": refresh, "scopes": scopes,
                             "client_id": "x", "client_secret": "SECRETVALUE"}), encoding="utf-8")
    return p


def status_for(tmp_path, path, issued=None, now=None):
    agent, _ = agent_for({})
    s = dataclasses.replace(agent.settings, google_token_file=path)
    if issued:
        update_user_settings({}, s.db_path)
        import sqlite3
        conn = sqlite3.connect(s.db_path)
        conn.execute("UPDATE user_settings SET google_token_issued_at = ? WHERE id = 1", (issued.isoformat(),))
        conn.commit(); conn.close()
    return google_status(s, now)


def test_google_disconnected_cases(tmp_path):
    assert status_for(tmp_path, tmp_path / "none.json").reason == "Google 계정이 연결되지 않았습니다."
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert "읽을 수 없습니다" in status_for(tmp_path, bad).reason
    assert "권한이 부족" in status_for(tmp_path, token(tmp_path, scopes=SCOPES[:1])).reason
    assert "갱신 토큰" in status_for(tmp_path, token(tmp_path, refresh="")).reason


def test_google_connected_and_expiry(tmp_path):
    now = datetime(2026, 11, 19, 12, 0, tzinfo=TZ)
    p = token(tmp_path)
    fresh = status_for(tmp_path, p, issued=now - timedelta(days=1), now=now)
    assert fresh.status == "CONNECTED" and fresh.expires_soon is False
    assert fresh.expires_at.startswith("2026-11-25T12:00")
    soon = status_for(tmp_path, p, issued=now - timedelta(days=6), now=now)
    assert soon.status == "CONNECTED" and soon.expires_soon is True
    old = status_for(tmp_path, p, issued=now - timedelta(days=8), now=now)
    assert old.status == "DISCONNECTED" and "7일이 지나" in old.reason


def test_google_status_api_hides_token(tmp_path):
    c, _ = setup(google_token_file=token(tmp_path))
    with c:
        r = c.get("/api/auth/google/status")
    assert r.status_code == 200 and r.json()["status"] == "CONNECTED" and r.json()["issued_at"]
    assert "ACCESSVALUE" not in r.text and "SECRETVALUE" not in r.text
