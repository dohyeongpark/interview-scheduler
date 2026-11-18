"""Google OAuth 사용자 토큰 (Gmail·Calendar 공통).

서버는 동의 화면을 열지 않는다. 토큰 파일(GOOGLE_TOKEN_FILE)을 읽고 필요하면 갱신만 한다.
- 토큰 없음            → MISSING_API_KEY ("Google 연결 필요")
- scope 부족·갱신 실패 → AUTH_FAILED ("Google 다시 연결")  ← Testing 모드는 refresh token 7일 만료

처음 동의: backend/scripts/google_login.py (Desktop 클라이언트, InstalledAppFlow).
웹 콜백(/api/auth/google/*)은 M4 에서 붙인다.
"""
from __future__ import annotations

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from app.config import Settings, get_settings
from app.schemas.tool import ErrorCode
from app.tools.base import ApiError

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",    # restricted scope
    "https://www.googleapis.com/auth/calendar.events",   # sensitive scope
]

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
    if not creds.has_scopes(SCOPES):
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
