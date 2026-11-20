"""Google 웹 OAuth (SPEC §6.4).

GET /api/auth/google/start     → 302 Google 동의 화면 (offline + consent → refresh token 매번 받음)
GET /api/auth/google/callback  ?code&state | ?error&state
    state 확인(한 번만, 10분) → code 교환 → 권한(Gmail 읽기·Calendar 일정)·refresh token 확인
    → GOOGLE_TOKEN_FILE 에 저장, user_settings.google_status/google_token_issued_at 갱신
    → 303 GOOGLE_AUTH_DONE_URL?google=connected | ?google=error&reason=<코드>

- 클라이언트는 '웹 애플리케이션' 유형 (GOOGLE_WEB_CLIENT_FILE, 최상위 키 'web'). 파일 내용은 응답·로그에 넣지 않는다
- PKCE code_verifier 는 state 와 함께 메모리에만 둔다 (서버를 다시 켜면 진행 중인 연결은 다시 시작)
- 데스크톱 대안: scripts/google_login.py
"""
from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.api.errors import ApiProblem
from app.config import TZ
from app.integrations.google_auth import SCOPES, has_required_scopes
from app.repositories.settings import set_google_connection

router = APIRouter(prefix="/api/auth/google", tags=["auth"])

STATE_TTL_SEC = 600
_pending: dict[str, tuple[float, str | None]] = {}     # state → (만든 시각, code_verifier)


def _client_config(settings: Any) -> dict[str, Any]:
    path = settings.google_web_client_file
    if not path.exists():
        raise ApiProblem(503, "MISSING_API_KEY", "Google 웹 OAuth 클라이언트 파일이 없습니다. GOOGLE_WEB_CLIENT_FILE 을 확인하세요.")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiProblem(503, "AUTH_FAILED", "Google 웹 OAuth 클라이언트 파일을 읽을 수 없습니다.")
    if "web" not in config:
        raise ApiProblem(503, "AUTH_FAILED", "Google OAuth 클라이언트가 '웹 애플리케이션' 유형이 아닙니다.")
    return config


def _flow(settings: Any, **kwargs: Any) -> Any:
    from google_auth_oauthlib.flow import Flow

    return Flow.from_client_config(_client_config(settings), scopes=SCOPES,
                                   redirect_uri=settings.google_redirect_uri, **kwargs)


def _done(settings: Any, **params: str) -> RedirectResponse:
    url = settings.google_auth_done_url
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}{urlencode(params)}", status_code=303)


def _take_state(state: str | None) -> tuple[bool, str | None]:
    now = time.monotonic()
    for k in [k for k, (t, _) in _pending.items() if now - t > STATE_TTL_SEC]:
        _pending.pop(k, None)
    if not state or state not in _pending:
        return False, None
    return True, _pending.pop(state)[1]


@router.get("/start", summary="Google 동의 화면으로 이동", status_code=302)
def start(request: Request) -> RedirectResponse:
    settings = request.app.state.agent.settings
    flow = _flow(settings)
    state = secrets.token_urlsafe(24)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", state=state)
    _pending[state] = (time.monotonic(), flow.code_verifier)
    return RedirectResponse(url, status_code=302)


@router.get("/callback", summary="토큰 저장 후 설정 화면으로 이동")
def callback(request: Request, code: str | None = None, state: str | None = None,
             error: str | None = None) -> RedirectResponse:
    settings = request.app.state.agent.settings
    ok, verifier = _take_state(state)
    if not ok:
        return _done(settings, google="error", reason="INVALID_STATE")
    if error or not code:
        return _done(settings, google="error", reason="ACCESS_DENIED" if error == "access_denied" else "NO_CODE")

    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")   # 일부 권한만 동의하면 예외 대신 아래에서 직접 확인
    flow = _flow(settings, state=state, code_verifier=verifier, autogenerate_code_verifier=False)
    try:
        flow.fetch_token(code=code)
    except Exception:  # noqa: BLE001 — 원본 메시지에 클라이언트 정보가 섞일 수 있어 코드만 넘긴다
        return _done(settings, google="error", reason="TOKEN_EXCHANGE_FAILED")
    creds = flow.credentials
    granted = flow.oauth2session.token.get("scope") or creds.scopes or []
    granted = granted.split() if isinstance(granted, str) else list(granted)
    if not has_required_scopes(granted):
        return _done(settings, google="error", reason="SCOPES_MISSING")
    if not creds.refresh_token:
        return _done(settings, google="error", reason="NO_REFRESH_TOKEN")

    path = settings.google_token_file
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(creds.to_json(), encoding="utf-8")
    os.replace(tmp, path)
    set_google_connection("CONNECTED", datetime.now(TZ).isoformat(timespec="seconds"), settings.db_path)
    return _done(settings, google="connected")
