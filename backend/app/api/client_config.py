"""GET /api/config — 화면(브라우저)이 시작할 때 받는 공개 설정.

카카오 JavaScript 키는 브라우저 코드에 들어가는 공개용 키다 (도메인 제한이 보호 수단). 서버 키(LLM·ODsay·카카오 REST·Google)는
절대 싣지 않는다. 키가 없으면 null → 화면은 지도 대신 시각 목록을 보여 준다.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(tags=["system"])


class ClientConfig(BaseModel):
    kakao_js_key: str | None = None
    schedule_backend: str = "local"   # 기존 일정 확인 방식: local(개발용 로컬 일정) | google(Google Calendar)


@router.get("/api/config", response_model=ClientConfig, summary="화면용 공개 설정 (지도 키)")
def client_config(request: Request) -> ClientConfig:
    s = request.app.state.agent.settings
    return ClientConfig(kakao_js_key=s.kakao_js_key or None, schedule_backend=s.schedule_backend.value)
