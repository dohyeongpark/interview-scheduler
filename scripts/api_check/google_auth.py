"""Google OAuth (Desktop 클라이언트, InstalledAppFlow).

Gmail·Calendar 점검이 token.json 하나를 같이 쓴다. 동의는 한 번만 하면 된다.
"""
from __future__ import annotations

import json
import os
import sys

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from common import ROOT

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",    # restricted scope
    "https://www.googleapis.com/auth/calendar.events",   # sensitive scope
]

CREDENTIALS_FILE = ROOT / os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
TOKEN_FILE = ROOT / os.getenv("GOOGLE_TOKEN_FILE", "token.json")


def get_credentials(reauth: bool = False) -> Credentials:
    creds: Credentials | None = None

    if TOKEN_FILE.exists() and not reauth:
        # scopes 인자를 넘기면 파일 값을 덮어쓰므로 넘기지 않고 읽은 뒤 확인한다.
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
        if not creds.has_scopes(SCOPES):
            print("[auth] token.json 의 scope 가 부족합니다 → 다시 동의")
            creds = None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
            print("[auth] access token 갱신")
            return creds
        except RefreshError as e:
            # Testing 모드는 refresh token 이 7일 뒤 만료된다 → 서비스에서는 AUTH_FAILED
            print(f"[auth] refresh 실패 → AUTH_FAILED 상황 ({e}). 다시 동의합니다.")

    if not CREDENTIALS_FILE.exists():
        print(f"[MISSING_API_KEY] {CREDENTIALS_FILE} 가 없습니다. README 의 Google 설정을 따라 받으세요.")
        sys.exit(2)

    info = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
    kind = info.get("type") or next(iter(info), "")  # 서비스 계정: type 필드 / OAuth 클라이언트: installed·web
    if kind != "installed":
        print(f"[AUTH_FAILED] {CREDENTIALS_FILE.name} 의 종류가 '{kind}' 입니다. "
              "OAuth 클라이언트(데스크톱 앱) JSON 이 필요합니다 — 최상위 키가 'installed' 인 파일. "
              "서비스 계정 키(type=service_account)로는 개인 Gmail 을 읽을 수 없습니다.")
        sys.exit(2)

    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    print(f"[auth] token 저장: {TOKEN_FILE}")
    return creds
