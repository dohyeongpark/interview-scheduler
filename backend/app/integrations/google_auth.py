"""Google OAuth 사용자 토큰 (Gmail·Calendar 공통).

서버는 동의 화면을 열지 않는다. 토큰 파일(GOOGLE_TOKEN_FILE)을 읽고 필요하면 갱신만 한다.
- 토큰 없음            → MISSING_API_KEY ("Google 연결 필요")
- scope 부족·갱신 실패 → AUTH_FAILED ("Google 다시 연결")  ← Testing 모드는 refresh token 7일 만료

처음 동의: 웹 /api/auth/google/start (app/api/google_oauth.py, 웹 클라이언트)
          또는 backend/scripts/google_login.py (Desktop 클라이언트, InstalledAppFlow).
"""
from __future__ import annotations

import socket
from typing import Any

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from app.config import Settings, get_settings
from app.schemas.tool import ErrorCode
from app.tools.base import ApiError

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"

SCOPES = [
    GMAIL_SCOPE,      # restricted scope
    CALENDAR_SCOPE,   # sensitive scope (일정 읽기·쓰기·삭제 + '면접' 보조 캘린더 생성)
]


def has_required_scopes(granted: Any) -> bool:
    """최소 필수 권한 확인: Gmail 읽기 + Calendar(전체 또는 events — 기존 토큰 호환)."""
    s = set(granted.split() if isinstance(granted, str) else (granted or []))
    return GMAIL_SCOPE in s and (CALENDAR_SCOPE in s or CALENDAR_EVENTS_SCOPE in s)


def has_calendar_manage_scope(granted: Any) -> bool:
    """보조 캘린더('면접') 생성·조회에 필요한 전체 Calendar 권한이 있는가."""
    s = set(granted.split() if isinstance(granted, str) else (granted or []))
    return CALENDAR_SCOPE in s

RECONNECT = "설정 화면에서 Google 을 다시 연결하세요."


def load_credentials(settings: Settings | None = None) -> Credentials:
    s = settings or get_settings()
    path = s.google_token_file
    if not path.exists():
        raise ApiError(ErrorCode.MISSING_API_KEY, "Google 계정이 연결되지 않았습니다. " + RECONNECT)

    try:
        # scopes 인자를 넘기면 파일 값을 덮어쓰므로 넘기지 않고 읽은 뒤 확인한다.
        creds = Credentials.from_authorized_user_file(str(path))
    except (ValueError, KeyError) as e:
        raise ApiError(ErrorCode.AUTH_FAILED, "Google 토큰 파일을 읽을 수 없습니다. " + RECONNECT) from e
    if not has_required_scopes(creds.scopes):
        raise ApiError(ErrorCode.AUTH_FAILED, "Google 권한(Gmail·Calendar)이 부족합니다. " + RECONNECT)

    if creds.valid:
        return creds
    if not creds.refresh_token:
        raise ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. " + RECONNECT)
    try:
        creds.refresh(Request())
    except RefreshError as e:
        raise ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. " + RECONNECT) from e
    path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def http_error(e: Exception, service: str) -> ApiError:
    """googleapiclient HttpError → SPEC §4.2 실패 코드."""
    status = getattr(getattr(e, "resp", None), "status", None)
    text = str(getattr(e, "content", b"") or b"").lower()
    if status == 401:
        return ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. " + RECONNECT)
    if status == 429 or (status == 403 and "ratelimitexceeded" in text):  # rateLimitExceeded, userRateLimitExceeded
        return ApiError(ErrorCode.RATE_LIMITED, f"{service} API 호출 한도를 넘었습니다.")
    if status == 403:
        return ApiError(ErrorCode.AUTH_FAILED, f"{service} 접근 권한이 없습니다. " + RECONNECT)
    if status in (404, 410):  # 410: 이미 삭제된 일정
        return ApiError(ErrorCode.NOT_FOUND, f"{service} 항목을 찾을 수 없습니다.")
    return ApiError(ErrorCode.UPSTREAM_ERROR, f"{service} API 오류 (HTTP {status}).")


def execute(request: Any, service: str) -> Any:
    """googleapiclient 요청 실행. 모든 실패를 ApiError 로 바꾼다. 5xx 는 클라이언트가 1회 재시도."""
    from googleapiclient.errors import HttpError

    try:
        return request.execute(num_retries=1)
    except HttpError as e:
        raise http_error(e, service) from e
    except RefreshError as e:
        raise ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. " + RECONNECT) from e
    except (socket.timeout, TimeoutError) as e:
        raise ApiError(ErrorCode.TIMEOUT, f"{service} 응답 시간이 초과되었습니다.") from e
    except (TransportError, OSError) as e:
        raise ApiError(ErrorCode.UPSTREAM_ERROR, f"{service} 에 연결할 수 없습니다.") from e
