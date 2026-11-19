"""/api/auth/google/start·callback. 가짜 클라이언트 파일·가짜 Flow 만 쓴다 (네트워크·실제 secrets/ 없음)."""
from __future__ import annotations

import dataclasses
import json
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.api import google_oauth
from app.integrations.google_auth import SCOPES
from app.main import create_app
from app.repositories.settings import get_user_settings
from tests.agents.test_agent_e2e import agent_for

WEB = {"web": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "SECRETVALUE",
               "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token"}}


def setup(tmp_path, client=WEB, **over):
    cf = tmp_path / "web.json"
    if client is not None:
        cf.write_text(json.dumps(client), encoding="utf-8")
    agent, _ = agent_for({})
    agent.settings = dataclasses.replace(agent.settings, google_web_client_file=cf,
                                         google_token_file=tmp_path / "token.json", **over)
    google_oauth._pending.clear()
    return TestClient(create_app(agent.settings, agent=agent, validate=False), follow_redirects=False), agent


class FakeCreds:
    def __init__(self, refresh="r"):
        self.refresh_token, self.scopes = refresh, SCOPES

    def to_json(self):
        return json.dumps({"token": "ACCESSVALUE", "refresh_token": self.refresh_token, "scopes": self.scopes})


def fake_exchange(monkeypatch, scope=" ".join(SCOPES), refresh="r", fail=False):
    seen = {}

    def fetch_token(self, code):
        if fail:
            raise ValueError("invalid_grant SECRETVALUE")
        seen.update(code=code, verifier=self.code_verifier)
        self.oauth2session.token = {"scope": scope}

    from google_auth_oauthlib.flow import Flow
    monkeypatch.setattr(Flow, "fetch_token", fetch_token)
    monkeypatch.setattr(Flow, "credentials", property(lambda self: FakeCreds(refresh)))
    return seen


def start(c):
    r = c.get("/api/auth/google/start")
    assert r.status_code == 302
    return r, parse_qs(urlparse(r.headers["location"]).query)


def test_start_redirects_to_consent(tmp_path):
    c, _ = setup(tmp_path)
    with c:
        r, q = start(c)
    assert r.headers["location"].startswith("https://accounts.google.com/o/oauth2/auth")
    assert q["redirect_uri"] == ["http://localhost:8000/api/auth/google/callback"]
    assert set(q["scope"][0].split()) == set(SCOPES)
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"] and q["code_challenge_method"] == ["S256"]
    assert q["state"][0] in google_oauth._pending and "SECRETVALUE" not in r.headers["location"]


def test_callback_saves_token_and_status(tmp_path, monkeypatch):
    c, agent = setup(tmp_path)
    seen = fake_exchange(monkeypatch)
    with c:
        _, q = start(c)
        state = q["state"][0]
        r = c.get("/api/auth/google/callback", params={"code": "CODE", "state": state})
        assert r.status_code == 303 and r.headers["location"] == "/api/auth/google/status?google=connected"
        assert seen["code"] == "CODE" and seen["verifier"]                      # PKCE verifier 이어 받음
        assert json.loads((tmp_path / "token.json").read_text(encoding="utf-8"))["refresh_token"] == "r"
        row = get_user_settings(agent.settings.db_path)
        assert row["google_status"] == "CONNECTED" and row["google_token_issued_at"]
        st = c.get("/api/auth/google/status").json()
        assert st["status"] == "CONNECTED" and st["issued_at"] == row["google_token_issued_at"]
        again = c.get("/api/auth/google/callback", params={"code": "CODE", "state": state})
        assert "reason=INVALID_STATE" in again.headers["location"]              # state 는 한 번만


@pytest.mark.parametrize("params,exchange,reason", [
    ({"error": "access_denied"}, {}, "ACCESS_DENIED"),
    ({}, {}, "NO_CODE"),
    ({"code": "C"}, {"scope": SCOPES[1]}, "SCOPES_MISSING"),
    ({"code": "C"}, {"refresh": None}, "NO_REFRESH_TOKEN"),
    ({"code": "C"}, {"fail": True}, "TOKEN_EXCHANGE_FAILED"),
])
def test_callback_failures_do_not_save(tmp_path, monkeypatch, params, exchange, reason):
    c, agent = setup(tmp_path)
    fake_exchange(monkeypatch, **exchange)
    with c:
        _, q = start(c)
        r = c.get("/api/auth/google/callback", params={**params, "state": q["state"][0]})
    assert r.status_code == 303 and parse_qs(urlparse(r.headers["location"]).query) == {
        "google": ["error"], "reason": [reason]}
    assert "SECRETVALUE" not in r.headers["location"] and not (tmp_path / "token.json").exists()
    assert (get_user_settings(agent.settings.db_path) or {}).get("google_status") in (None, "DISCONNECTED")


def test_callback_rejects_unknown_or_expired_state(tmp_path, monkeypatch):
    c, _ = setup(tmp_path)
    fake_exchange(monkeypatch)
    with c:
        assert "INVALID_STATE" in c.get("/api/auth/google/callback", params={"code": "C", "state": "x"}).headers["location"]
        _, q = start(c)
        st = q["state"][0]
        google_oauth._pending[st] = (google_oauth._pending[st][0] - google_oauth.STATE_TTL_SEC - 1, None)
        assert "INVALID_STATE" in c.get("/api/auth/google/callback", params={"code": "C", "state": st}).headers["location"]


@pytest.mark.parametrize("client,code", [(None, "MISSING_API_KEY"), ({"installed": {}}, "AUTH_FAILED")])
def test_start_client_file_problems(tmp_path, client, code):
    c, _ = setup(tmp_path, client=client)
    with c:
        r = c.get("/api/auth/google/start")
    assert r.status_code == 503 and r.json()["error"]["code"] == code


def test_done_url_with_query(tmp_path, monkeypatch):
    c, _ = setup(tmp_path, google_auth_done_url="/index.html?tab=settings")
    fake_exchange(monkeypatch)
    with c:
        _, q = start(c)
        r = c.get("/api/auth/google/callback", params={"code": "C", "state": q["state"][0]})
    assert r.headers["location"] == "/index.html?tab=settings&google=connected"
