"""Gmail Tool — T6 search_interview_mails (SPEC §4.3, FR-04).

- 검색 결과 0건이면 응답에 'messages' 키가 없음 → NO_RESULT (API 점검 확인)
- 본문: text/plain 우선, 없으면 text/html 태그 제거, charset 처리 (점검 스크립트 extract_body)
- T6 출력은 본문 앞 500자(body_excerpt)만. 추출에 쓰는 본문 전체는 fetch_mail() 로 따로 가져온다 (SPEC §5.5)
- 이미 처리한 메일은 mail_records 를 보고 processed=true
- 개인 메일이므로 캐시하지 않고, record 모드에서도 픽스처를 저장하지 않는다. 테스트는 가짜 메일 픽스처로 재생
"""
from __future__ import annotations

import base64
import html
import logging
import re
import socket
import sqlite3
from datetime import date as Date
from datetime import datetime, time, timedelta
from typing import Any, Protocol

from google.auth.exceptions import RefreshError, TransportError
from pydantic import BaseModel, Field

from app.config import TZ, Settings, ToolMode, get_settings
from app.db import connect
from app.schemas.tool import ErrorCode, ToolResult
from app.tools.base import ApiError, safe_tool
from app.tools.cache import FixtureStore, make_key

log = logging.getLogger(__name__)

API = "gmail"
DEFAULT_KEYWORDS = "면접 OR 인터뷰 OR interview OR 전형"
EXCLUDE = "-category:promotions"
DEFAULT_SINCE_DAYS = 7
EXCERPT_CHARS = 500


class MailSearchInput(BaseModel):
    since: Date | None = Field(default=None, description="이 날짜 이후 받은 메일. 생략하면 7일 전")
    keywords: str | None = Field(default=None, max_length=200,
                                 description="Gmail 검색어. 생략하면 '면접 OR 인터뷰 OR interview OR 전형'")
    max_results: int = Field(default=10, ge=1, le=20, description="가져올 메일 수")


# ---- 클라이언트 (live / replay) ----

class GmailClient(Protocol):
    def list_messages(self, q: str, max_results: int) -> dict: ...
    def get_message(self, message_id: str) -> dict: ...


def _http_error(e: Exception) -> ApiError:
    status = getattr(getattr(e, "resp", None), "status", None)
    text = str(getattr(e, "content", b"") or b"").lower()
    if status == 401:
        return ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. 설정 화면에서 Google 을 다시 연결하세요.")
    if status == 429 or (status == 403 and "ratelimitexceeded" in text):  # rateLimitExceeded, userRateLimitExceeded
        return ApiError(ErrorCode.RATE_LIMITED, "Gmail API 호출 한도를 넘었습니다.")
    if status == 403:
        return ApiError(ErrorCode.AUTH_FAILED, "Gmail 접근 권한이 없습니다. 설정 화면에서 Google 을 다시 연결하세요.")
    if status == 404:
        return ApiError(ErrorCode.NOT_FOUND, "메일을 찾을 수 없습니다.")
    return ApiError(ErrorCode.UPSTREAM_ERROR, f"Gmail API 오류 (HTTP {status}).")


class LiveGmailClient:
    def __init__(self, settings: Settings):
        from googleapiclient.discovery import build

        from app.integrations.google_auth import load_credentials

        self._svc = build("gmail", "v1", credentials=load_credentials(settings), cache_discovery=False)

    def _run(self, request) -> dict:
        from googleapiclient.errors import HttpError

        try:
            return request.execute(num_retries=1)
        except HttpError as e:
            raise _http_error(e) from e
        except RefreshError as e:
            raise ApiError(ErrorCode.AUTH_FAILED, "Google 인증이 만료되었습니다. 설정 화면에서 Google 을 다시 연결하세요.") from e
        except (socket.timeout, TimeoutError) as e:
            raise ApiError(ErrorCode.TIMEOUT, "Gmail 응답 시간이 초과되었습니다.") from e
        except (TransportError, OSError) as e:
            raise ApiError(ErrorCode.UPSTREAM_ERROR, "Gmail 에 연결할 수 없습니다.") from e

    def list_messages(self, q: str, max_results: int) -> dict:
        return self._run(self._svc.users().messages().list(userId="me", q=q, maxResults=max_results))

    def get_message(self, message_id: str) -> dict:
        return self._run(self._svc.users().messages().get(userId="me", id=message_id, format="full"))


class FixtureGmailClient:
    """replay 모드. tests/fixtures/gmail/ 의 가짜 메일 응답을 읽는다."""

    def __init__(self, store: FixtureStore):
        self.store = store

    def _load(self, endpoint: str, params: dict) -> dict:
        key = make_key(API, endpoint, params)
        raw = self.store.load(key)
        if raw is None:
            raise ApiError(ErrorCode.FIXTURE_MISSING, f"픽스처가 없습니다: {self.store.path_for(key).name}")
        if raw.status == 404:
            raise ApiError(ErrorCode.NOT_FOUND, "메일을 찾을 수 없습니다.")
        if raw.status != 200:
            raise ApiError(ErrorCode.UPSTREAM_ERROR, f"Gmail API 오류 (HTTP {raw.status}).")
        return raw.body

    def list_messages(self, q: str, max_results: int) -> dict:
        return self._load("list", {"q": q, "max_results": max_results})

    def get_message(self, message_id: str) -> dict:
        return self._load("get", {"id": message_id})


def get_client(settings: Settings) -> GmailClient:
    if settings.tool_mode is ToolMode.REPLAY:
        return FixtureGmailClient(FixtureStore(settings.fixture_dir))
    return LiveGmailClient(settings)


# ---- 본문 추출 ----

def header(headers: list[dict], name: str) -> str:
    return next((h["value"] for h in headers if h["name"].lower() == name.lower()), "")


def _decode_part(part: dict) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    m = re.search(r'charset="?([\w-]+)"?', header(part.get("headers", []), "Content-Type"), re.I)
    try:
        return raw.decode(m.group(1) if m else "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def html_to_text(src: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", src, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def extract_body(payload: dict) -> str:
    """text/plain 우선, 없으면 text/html 을 텍스트로."""
    plain: list[str] = []
    htmls: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        if mime == "text/plain":
            plain.append(_decode_part(part))
        elif mime == "text/html":
            htmls.append(_decode_part(part))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if any(p.strip() for p in plain):
        return "\n".join(plain).strip()
    if htmls:
        return html_to_text("\n".join(htmls))
    return ""


def to_mail(msg: dict, body_chars: int | None = EXCERPT_CHARS) -> dict:
    hs = msg.get("payload", {}).get("headers", [])
    body = extract_body(msg.get("payload", {}))
    received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, TZ)
    mail = {
        "message_id": msg["id"],
        "thread_id": msg["threadId"],
        "subject": header(hs, "Subject"),
        "sender": header(hs, "From"),
        "received_at": received.isoformat(timespec="seconds"),
    }
    if body_chars is None:
        mail["body"] = body
    else:
        mail["body_excerpt"] = body[:body_chars]
    return mail


def _processed_ids(ids: list[str], settings: Settings) -> set[str]:
    if not ids:
        return set()
    try:
        conn = connect(settings.db_path)
        try:
            rows = conn.execute(
                f"SELECT message_id FROM mail_records WHERE processed_at IS NOT NULL "
                f"AND message_id IN ({','.join('?' * len(ids))})", ids,
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.warning("mail_records 조회 실패 (무시): %s", e)
        return set()
    return {r["message_id"] for r in rows}


def build_query(keywords: str | None, since: Date) -> str:
    """Gmail 검색어.

    - after: 는 epoch 초로 넘겨 시간대 해석 차이를 없앤다 (since 00:00 KST)
    - 프로모션 탭(채용 공고·뉴스레터)은 제외한다. 스팸·휴지통은 Gmail API 기본값으로 제외됨
    """
    start = datetime.combine(since, time.min, tzinfo=TZ)
    return f"({keywords or DEFAULT_KEYWORDS}) {EXCLUDE} after:{int(start.timestamp())}"


# ---- Tool ----

@safe_tool
def search_interview_mails(since: Date | str | None = None, keywords: str | None = None, max_results: int = 10,
                           settings: Settings | None = None) -> ToolResult:
    """T6. 면접 안내로 보이는 최근 메일 목록 (본문 앞부분만)."""
    s = settings or get_settings()
    args = MailSearchInput(since=since, keywords=keywords, max_results=max_results)
    day = args.since or (datetime.now(TZ).date() - timedelta(days=DEFAULT_SINCE_DAYS))
    q = build_query(args.keywords, day)

    client = get_client(s)
    listed = client.list_messages(q, args.max_results)
    refs = listed.get("messages") or []
    if not refs:
        raise ApiError(ErrorCode.NO_RESULT, f"{day.isoformat()} 이후 면접 관련 메일이 없습니다.")

    mails = [to_mail(client.get_message(r["id"])) for r in refs]
    done = _processed_ids([m["message_id"] for m in mails], s)
    for m in mails:
        m["processed"] = m["message_id"] in done
    mails.sort(key=lambda m: m["received_at"], reverse=True)
    return ToolResult.success({"query": q, "mails": mails}, basis=f"{day.isoformat()} 이후 받은 메일")


def fetch_mail(message_id: str, settings: Settings | None = None) -> dict[str, Any]:
    """분석 노드용 메일 전체 본문. Tool 이 아니며 실패하면 ApiError 를 던진다."""
    s = settings or get_settings()
    return to_mail(get_client(s).get_message(message_id), body_chars=None)
