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


def test_frontend_files_are_always_revalidated():
    """Cache-Control 이 없으면 브라우저가 일부 파일을 재확인 없이 오래 써서 새·옛 화면 파일이 섞인다."""
    agent, _ = agent_for({})
    with TestClient(create_app(agent.settings, agent=agent, validate=False)) as c:
        for path in ("/", "/js/app.js", "/js/components/panel.js", "/css/app.css", "/vendor/vue.global.prod.js"):
            r = c.get(path)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
        etag = c.get("/js/app.js").headers["etag"]
        again = c.get("/js/app.js", headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"        # 안 바뀌었으면 본문 없이 확인만
