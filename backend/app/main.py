"""FastAPI 앱 (SPEC §6.4, FR-17).

    uvicorn app.main:app --reload        # backend/ 에서

- 시작할 때 LLM 설정을 검사한다 (validate_llm). 빠지면 시작하지 않고 어떤 변수가 없는지 알려 준다
- DB 스키마를 만들고, 메인 Agent(+ 로깅 Agent 구독)를 하나 만들어 app.state.agent 에 둔다
- 오류 응답은 코드·안내 문구만 (app/api/errors.py, NFR-02)
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from app.api import chat, errors, google_oauth, interviews, logs, plans, settings as settings_api
from app.config import Settings, get_settings
from app.db import init_db


def create_app(settings: Settings | None = None, *, agent: Any = None, validate: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        s = settings or get_settings()
        if validate:
            s.validate_llm()          # ConfigError → 시작 실패 (빠진 변수 이름만 보여 줌, 값은 보이지 않음)
        init_db(s.db_path)
        if agent is None:
            from app.agents.agent import build_agent
            app.state.agent = build_agent(s)
        else:
            app.state.agent = agent
        app.state.settings = s
        yield

    app = FastAPI(title="면접 이동 플래너 API", version="0.1.0", lifespan=lifespan)
    errors.install(app)
    app.include_router(chat.router)
    app.include_router(plans.router)
    app.include_router(interviews.router)
    app.include_router(logs.router)
    app.include_router(settings_api.router)
    app.include_router(google_oauth.router)

    @app.get("/api/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
