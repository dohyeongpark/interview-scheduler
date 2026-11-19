"""화면 정적 파일 서빙 — / 는 index.html, .js 는 모듈 스크립트로 실행되는 MIME, /api 가 가려지지 않음."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from tests.agents.test_agent_e2e import agent_for


def test_frontend_served_with_module_mime():
    agent, _ = agent_for({})
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        r = c.get("/")
        assert r.status_code == 200 and 'src="js/app.js"' in r.text and "vendor/vue.global.prod.js" in r.text
        for path in ("/js/app.js", "/js/views/chat.js", "/vendor/vue.global.prod.js"):
            assert c.get(path).headers["content-type"].startswith("text/javascript"), path
        assert c.get("/css/app.css").headers["content-type"].startswith("text/css")
        assert c.get("/api/health").json() == {"status": "ok"}          # /api 가 정적 파일에 가려지지 않음
        assert c.get("/api/nope").json()["error"]["code"] == "NOT_FOUND"
