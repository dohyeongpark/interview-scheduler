"""Google 계정 연결 (처음 한 번, 또는 토큰 만료 후).

브라우저에서 Gmail 읽기·Calendar 일정 권한에 동의하면 GOOGLE_TOKEN_FILE 에 토큰을 저장한다.
OAuth 클라이언트는 '데스크톱 앱' 유형이어야 한다 (credentials.json 최상위 키 'installed').

    cd backend
    .venv\\Scripts\\python scripts\\google_login.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.integrations.google_auth import SCOPES  # noqa: E402


def main() -> None:
    s = get_settings()
    cred_file = s.google_credentials_file
    if not cred_file.exists():
        sys.exit(f"[MISSING_API_KEY] {cred_file} 가 없습니다. scripts/api_check/README.md §1-1 을 따라 받으세요.")
    kind = next(iter(json.loads(cred_file.read_text(encoding="utf-8"))), "")
    if kind != "installed":
        sys.exit(f"[AUTH_FAILED] {cred_file.name} 가 데스크톱 앱 OAuth 클라이언트가 아닙니다 (최상위 키 '{kind}').")

    flow = InstalledAppFlow.from_client_secrets_file(str(cred_file), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    s.google_token_file.parent.mkdir(parents=True, exist_ok=True)
    s.google_token_file.write_text(creds.to_json(), encoding="utf-8")
    print(f"토큰 저장: {s.google_token_file}")


if __name__ == "__main__":
    main()
