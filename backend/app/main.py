"""FastAPI 앱 (SPEC §6.4, FR-17).

    uvicorn app.main:app --reload        # backend/ 에서

- 시작할 때 LLM 설정을 검사한다 (validate_llm). 빠지면 시작하지 않고 어떤 변수가 없는지 알려 준다
- DB 스키마를 만들고, 메인 Agent(+ 로깅 Agent 구독)를 하나 만들어 app.state.agent 에 둔다
- 오류 응답은 코드·안내 문구만 (app/api/errors.py, NFR-02)
- 화면: ../frontend 를 / 에 정적 파일로 서빙 (Vue 3, 빌드 없음)
- 지난 면접 정리: 시작할 때 한 번 + PURGE_INTERVAL_SEC 마다, 일정이 모두 끝난 면접과 그 계획을 지운다
  [결정 2026-11-19]. 테스트처럼 agent 를 넣어 만든 앱은 기본으로 하지 않는다 (purge=True 로 켬)
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import chat, client_config, errors, go, google_oauth, interviews, logs, plans, settings as settings_api
from app.config import BACKEND_DIR, Settings, get_settings
from app.db import init_db
from app.repositories.interviews import purge_past_interviews

log = logging.getLogger(__name__)
PURGE_INTERVAL_SEC = 600
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"   # Vue 3 화면 (빌드 없음) — 같은 출처라 CORS 설정 없음


class FrontendFiles(StaticFiles):
    """화면 파일은 늘 서버에 확인하게 한다 (Cache-Control: no-cache → 바뀐 게 없으면 304).
    지시가 없으면 브라우저가 수정 시각만 보고 일부 파일을 재확인 없이 오래 쓴다 → 파일마다 새·옛 버전이 섞여 화면이 깨진다."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def purge_once(db_path: Any) -> list[int]:
    try:
        gone = purge_past_interviews(db_path=db_path)
    except Exception:  # noqa: BLE001 — 정리 실패로 서버가 멈추지 않게
        log.exception("지난 면접 정리 실패")
        return []
    if gone:
        log.info("지난 면접 %d건과 그 계획을 지움", len(gone))
    return gone


async def _purge_loop(db_path: Any, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(purge_once, db_path)


def create_app(settings: Settings | None = None, *, agent: Any = None, validate: bool = True,
               purge: bool | None = None, purge_interval: float = PURGE_INTERVAL_SEC) -> FastAPI:
    do_purge = agent is None if purge is None else purge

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
        task = None
        if do_purge:
            purge_once(s.db_path)
            task = asyncio.create_task(_purge_loop(s.db_path, purge_interval))
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="면접 이동 플래너 API", version="0.1.0", lifespan=lifespan)
    errors.install(app)
    app.include_router(chat.router)
    app.include_router(plans.router)
    app.include_router(interviews.router)
    app.include_router(logs.router)
    app.include_router(settings_api.router)
    app.include_router(google_oauth.router)
    app.include_router(go.router)
    app.include_router(client_config.router)

    @app.get("/api/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    if FRONTEND_DIR.is_dir():   # /api·/docs 뒤에 둔다 (앞의 경로가 먼저 맞춰짐)
        # Windows 는 레지스트리 값 때문에 .js 를 text/plain 으로 내보낼 수 있다 → 모듈 스크립트가 막힘
        mimetypes.add_type("text/javascript", ".js")
        mimetypes.add_type("text/css", ".css")
        app.mount("/", FrontendFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app


app = create_app()
