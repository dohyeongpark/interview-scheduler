"""call_api 공통 래퍼: 모드별 동작, 캐시, 픽스처, 재시도, 오류 변환."""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from typing import Any

import pytest

from app.config import ToolMode, get_settings
from app.db import connect, init_db
from app.schemas.tool import ErrorCode, ToolResult
from app.tools import http
from app.tools.base import ApiError, require_key, safe_tool
from app.tools.cache import FixtureStore, RawResponse, make_key


def parse_error(status: int, body: Any) -> ApiError | None:
    if isinstance(body, dict) and "error" in body:
        code = {"bad": ErrorCode.INVALID_INPUT, "down": ErrorCode.UPSTREAM_ERROR}[body["error"]]
        return ApiError(code, body["error"])
    return None


def req(**params: Any) -> http.ApiRequest:
    return http.ApiRequest(
        api="fake", endpoint="search", url="https://example.invalid/search",
        params=params or {"q": "강남"}, secret_params={"apiKey": "SECRET"}, headers={"Authorization": "SECRET"},
    )


@pytest.fixture
def settings_for(tmp_path):
    def make(mode: ToolMode, **over: Any):
        fields = {"tool_mode": mode, "fixture_dir": tmp_path / "fx", **over}
        fields.setdefault("db_path", init_db(tmp_path / "t.db"))
        return dataclasses.replace(get_settings(), **fields)
    return make


@pytest.fixture
def fake_http(monkeypatch):
    """응답 목록을 순서대로 돌려주는 가짜 http_get. calls 에 실제로 보낸 인자를 남긴다."""
    class Fake:
        def __init__(self):
            self.responses: list[RawResponse | ApiError] = []
            self.calls: list[dict] = []

        def __call__(self, url, params, headers):
            self.calls.append({"url": url, "params": params, "headers": headers})
            r = self.responses.pop(0)
            if isinstance(r, ApiError):
                raise r
            return r

    fake = Fake()
    monkeypatch.setattr(http, "http_get", fake)
    return fake


# ---- 키 ----

def test_key_rounds_coords_and_ignores_order():
    a = make_key("odsay", "x", {"SX": 128.59361234, "SY": 35.8655})
    b = make_key("odsay", "x", {"SY": 35.86549, "SX": 128.59359})
    assert a == b
    assert a != make_key("odsay", "x", {"SX": 128.5937, "SY": 35.8655})


# ---- live ----

def test_live_calls_then_caches(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [RawResponse(200, {"result": 1})]

    first = http.call_api(req(), parse_error, s)
    second = http.call_api(req(), parse_error, s)

    assert (first.data, first.cached) == ({"result": 1}, False)
    assert (second.data, second.cached) == ({"result": 1}, True)
    assert len(fake_http.calls) == 1
    assert fake_http.calls[0]["params"]["apiKey"] == "SECRET"  # 실호출에는 키가 들어감


def test_live_error_not_cached(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [RawResponse(200, {"error": "bad"}), RawResponse(200, {"result": 1})]

    with pytest.raises(ApiError) as e:
        http.call_api(req(), parse_error, s)
    assert e.value.code is ErrorCode.INVALID_INPUT
    assert http.call_api(req(), parse_error, s).cached is False
    assert len(fake_http.calls) == 2  # INVALID_INPUT 은 재시도하지 않음


def test_cache_expiry(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [RawResponse(200, {"v": 1}), RawResponse(200, {"v": 2})]
    http.call_api(req(), parse_error, s)
    with connect(s.db_path) as conn:
        conn.execute("UPDATE cache_entries SET expires_at = '2000-01-01T00:00:00+09:00'")

    assert http.call_api(req(), parse_error, dataclasses.replace(s, cache_ignore_expiry=True)).data == {"v": 1}
    assert http.call_api(req(), parse_error, s).data == {"v": 2}


def test_cache_failure_is_ignored(settings_for, fake_http, tmp_path):
    s = settings_for(ToolMode.LIVE, db_path=tmp_path / "no_tables.db")  # 테이블 없는 DB
    fake_http.responses = [RawResponse(200, {"v": 1})]
    assert http.call_api(req(), parse_error, s).data == {"v": 1}


# ---- 재시도 ----

def test_upstream_error_retried_once(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [RawResponse(200, {"error": "down"}), RawResponse(200, {"v": 1})]
    assert http.call_api(req(), parse_error, s).data == {"v": 1}
    assert len(fake_http.calls) == 2


def test_timeout_retried_then_raised(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [ApiError(ErrorCode.TIMEOUT, "t"), ApiError(ErrorCode.TIMEOUT, "t")]
    with pytest.raises(ApiError) as e:
        http.call_api(req(), parse_error, s)
    assert e.value.code is ErrorCode.TIMEOUT
    assert len(fake_http.calls) == 2


def test_non_json_or_http_error_is_upstream(settings_for, fake_http):
    s = settings_for(ToolMode.LIVE)
    fake_http.responses = [RawResponse(502, "<html>bad gateway</html>")] * 2
    with pytest.raises(ApiError) as e:
        http.call_api(req(), parse_error, s)
    assert e.value.code is ErrorCode.UPSTREAM_ERROR


# ---- record / replay ----

def test_record_saves_fixture_without_secrets(settings_for, fake_http):
    s = settings_for(ToolMode.RECORD)
    fake_http.responses = [RawResponse(200, {"error": "bad"})]
    with pytest.raises(ApiError):
        http.call_api(req(), parse_error, s)

    path = FixtureStore(s.fixture_dir).path_for(make_key("fake", "search", {"q": "강남"}))
    text = path.read_text(encoding="utf-8")
    assert "SECRET" not in text
    assert json.loads(text) == {"request": {"q": "강남"}, "status": 200, "body": {"error": "bad"}}


def test_record_reuses_existing_fixture(settings_for, fake_http):
    s = settings_for(ToolMode.RECORD)
    FixtureStore(s.fixture_dir).save(make_key("fake", "search", {"q": "강남"}), {"q": "강남"},
                                     RawResponse(200, {"v": "old"}))
    r = http.call_api(req(), parse_error, s)
    assert (r.data, r.cached) == ({"v": "old"}, True)
    assert fake_http.calls == []  # 이미 녹화한 요청은 다시 호출하지 않음 (요금 절약)


def test_replay_reads_fixture_and_parses_errors(settings_for, fake_http):
    s = settings_for(ToolMode.REPLAY)
    store = FixtureStore(s.fixture_dir)
    store.save(make_key("fake", "search", {"q": "ok"}), {"q": "ok"}, RawResponse(200, {"v": 1}))
    store.save(make_key("fake", "search", {"q": "bad"}), {"q": "bad"}, RawResponse(200, {"error": "bad"}))

    assert http.call_api(req(q="ok"), parse_error, s).data == {"v": 1}
    with pytest.raises(ApiError) as e:
        http.call_api(req(q="bad"), parse_error, s)
    assert e.value.code is ErrorCode.INVALID_INPUT
    with pytest.raises(ApiError) as e:
        http.call_api(req(q="none"), parse_error, s)
    assert e.value.code is ErrorCode.FIXTURE_MISSING
    assert fake_http.calls == []  # 네트워크 없음


def test_replay_does_not_touch_db(settings_for, tmp_path):
    s = settings_for(ToolMode.REPLAY, db_path=tmp_path / "absent" / "x.db")
    with pytest.raises(ApiError):
        http.call_api(req(), parse_error, s)
    assert not (tmp_path / "absent").exists()


# ---- base ----

def test_safe_tool_converts_errors():
    @safe_tool
    def missing() -> ToolResult:
        require_key("", "KAKAO_REST_API_KEY")
        return ToolResult.success({})

    @safe_tool
    def boom() -> ToolResult:
        raise sqlite3.OperationalError("secret path C:/x")

    r1, r2 = missing(), boom()
    assert r1.error.code is ErrorCode.MISSING_API_KEY
    assert r2.error.code is ErrorCode.UPSTREAM_ERROR
    assert "secret" not in r2.error.message
