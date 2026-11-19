"""T6 search_interview_mails, fetch_mail, Google 토큰 로딩.

개인 메일을 저장하지 않도록 Gmail 응답 모양을 흉내 낸 가짜 메일을 임시 픽스처 폴더에 만들어 재생한다.
"""
from __future__ import annotations

import base64
import dataclasses
import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.config import TZ, ToolMode, get_settings
from app.db import connect, init_db, now_iso
from app.integrations import google_auth
from app.schemas.tool import ErrorCode
from app.tools import gmail
from app.tools.base import ApiError
from app.tools.cache import FixtureStore, RawResponse, make_key

SINCE = date(2026, 11, 11)
QUERY = gmail.build_query(None, SINCE)


def b64(text: str, charset: str = "utf-8") -> str:
    return base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")


def part(mime: str, text: str, charset: str = "utf-8") -> dict:
    return {"mimeType": mime, "headers": [{"name": "Content-Type", "value": f'{mime}; charset="{charset}"'}],
            "body": {"data": b64(text, charset)}}


def message(mid: str, tid: str, subject: str, received: str, payload: dict) -> dict:
    ms = int(datetime.fromisoformat(received).timestamp() * 1000)
    payload = {**payload, "headers": [{"name": "Subject", "value": subject},
                                      {"name": "From", "value": "채용팀 <recruit@example.com>"}]}
    return {"id": mid, "threadId": tid, "internalDate": str(ms), "payload": payload}


PLAIN = "안녕하세요. 1차 면접 안내드립니다.\n일시: 2026년 11월 24일(화) 오후 2시\n장소: 서울 강남구 테헤란로 212\n" + "가" * 600
MAILS = {
    "m1": message("m1", "t1", "[면접 안내] 1차 면접", "2026-11-12T11:20:00+09:00",
                  {"mimeType": "multipart/alternative",
                   "parts": [part("text/plain", PLAIN), part("text/html", "<p>무시됨</p>")]}),
    "m2": message("m2", "t2", "인터뷰 일정 변경", "2026-11-12T15:21:00+09:00",
                  {"mimeType": "multipart/mixed", "parts": [
                      {"mimeType": "multipart/alternative", "parts": [
                          part("text/html", "<html><style>p{}</style><p>면접 시간이 <b>오후 4시</b>로&nbsp;변경</p>"
                                            "<br>감사합니다</html>", "euc-kr")]}]}),
}


@pytest.fixture
def s(tmp_path):
    settings = dataclasses.replace(get_settings(), tool_mode=ToolMode.REPLAY, fixture_dir=tmp_path / "fx",
                                   db_path=init_db(tmp_path / "t.db"))
    store = FixtureStore(settings.fixture_dir)
    store.save(make_key("gmail", "list", {"q": QUERY, "max_results": 20}), {},
               RawResponse(200, {"messages": [{"id": "m1", "threadId": "t1"}, {"id": "m2", "threadId": "t2"}],
                                 "resultSizeEstimate": 2}))
    store.save(make_key("gmail", "list", {"q": gmail.build_query("zzqx", SINCE), "max_results": 20}), {},
               RawResponse(200, {"resultSizeEstimate": 0}))  # 0건이면 messages 키가 없음
    for mid, msg in MAILS.items():
        store.save(make_key("gmail", "get", {"id": mid}), {}, RawResponse(200, msg))
    store.save(make_key("gmail", "get", {"id": "gone"}), {}, RawResponse(404, {"error": {"code": 404}}))
    return settings


# ---- T6 ----

def test_search_returns_newest_first_with_excerpt(s):
    r = gmail.search_interview_mails(SINCE, settings=s)
    assert r.ok
    mails = r.data["mails"]
    assert [m["message_id"] for m in mails] == ["m2", "m1"]
    m1 = mails[1]
    assert m1["thread_id"] == "t1"
    assert m1["subject"] == "[면접 안내] 1차 면접"
    assert m1["received_at"] == "2026-11-12T11:20:00+09:00"
    assert len(m1["body_excerpt"]) == gmail.EXCERPT_CHARS
    assert m1["body_excerpt"].startswith("안녕하세요. 1차 면접")  # text/plain 우선
    assert "body" not in m1  # 본문 전체는 T6 결과에 넣지 않음
    assert r.meta.basis == "2026-11-11 이후 받은 메일"


def test_html_only_mail_is_converted_and_decoded(s):
    m2 = gmail.search_interview_mails(SINCE, settings=s).data["mails"][0]
    assert m2["body_excerpt"] == "면접 시간이 오후 4시 로 변경\n\n감사합니다"  # euc-kr, 태그·style 제거, 문단 구분 유지


def test_processed_flag_from_mail_records(s):
    with connect(s.db_path) as conn:
        conn.execute("INSERT INTO mail_records (message_id, thread_id, received_at, processed_at) VALUES (?,?,?,?)",
                     ("m1", "t1", now_iso(), now_iso()))
    mails = {m["message_id"]: m for m in gmail.search_interview_mails(SINCE, settings=s).data["mails"]}
    assert mails["m1"]["processed"] is True
    assert mails["m2"]["processed"] is False


def test_no_result(s):
    r = gmail.search_interview_mails(SINCE, keywords="zzqx", settings=s)
    assert r.error.code is ErrorCode.NO_RESULT


def test_invalid_max_results(s):
    assert gmail.search_interview_mails(SINCE, max_results=21, settings=s).error.code is ErrorCode.INVALID_INPUT


def test_build_query_uses_kst_midnight_epoch_and_skips_promotions():
    expected = int(datetime(2026, 11, 11, tzinfo=TZ).timestamp())
    assert gmail.build_query(None, SINCE) == f"({gmail.DEFAULT_KEYWORDS}) -category:promotions after:{expected}"
    assert "-category:promotions" in gmail.build_query("subject:면접", SINCE)  # 키워드를 바꿔도 제외 유지


# ---- fetch_mail ----

def test_fetch_mail_full_body(s):
    mail = gmail.fetch_mail("m1", settings=s)
    assert mail["body"] == PLAIN
    assert "body_excerpt" not in mail


def test_fetch_mail_not_found(s):
    with pytest.raises(ApiError) as e:
        gmail.fetch_mail("gone", settings=s)
    assert e.value.code is ErrorCode.NOT_FOUND


# ---- 토큰 ----

def live(s, tmp_path, token: dict | None):
    path = tmp_path / "token.json"
    if token is not None:
        path.write_text(json.dumps(token), encoding="utf-8")
    return dataclasses.replace(s, tool_mode=ToolMode.LIVE, google_token_file=path)


TOKEN = {"token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s",
         "token_uri": "https://oauth2.googleapis.com/token", "expiry": "2099-01-01T00:00:00Z"}


def test_missing_token_is_missing_api_key(s, tmp_path):
    r = gmail.search_interview_mails(SINCE, settings=live(s, tmp_path, None))
    assert r.error.code is ErrorCode.MISSING_API_KEY


def test_token_without_scopes_is_auth_failed(s, tmp_path):
    token = {**TOKEN, "scopes": ["https://www.googleapis.com/auth/gmail.readonly"]}
    r = gmail.search_interview_mails(SINCE, settings=live(s, tmp_path, token))
    assert r.error.code is ErrorCode.AUTH_FAILED
    assert "다시 연결" in r.error.message


def test_broken_token_file_is_auth_failed(s, tmp_path):
    r = gmail.search_interview_mails(SINCE, settings=live(s, tmp_path, {"oops": 1}))
    assert r.error.code is ErrorCode.AUTH_FAILED


def test_valid_token_loads(s, tmp_path):
    creds = google_auth.load_credentials(live(s, tmp_path, {**TOKEN, "scopes": google_auth.SCOPES}))
    assert creds.valid


@pytest.mark.parametrize(("status", "content", "code"), [
    (401, b"", ErrorCode.AUTH_FAILED),
    (403, b'{"error":{"errors":[{"reason":"insufficientPermissions"}]}}', ErrorCode.AUTH_FAILED),
    (403, b'{"error":{"errors":[{"reason":"userRateLimitExceeded"}]}}', ErrorCode.RATE_LIMITED),
    (429, b"", ErrorCode.RATE_LIMITED),
    (404, b"", ErrorCode.NOT_FOUND),
    (410, b"", ErrorCode.NOT_FOUND),
    (500, b"", ErrorCode.UPSTREAM_ERROR),
])
def test_http_error_mapping(status, content, code):
    err = SimpleNamespace(resp=SimpleNamespace(status=status), content=content)
    assert google_auth.http_error(err, "Gmail").code is code
