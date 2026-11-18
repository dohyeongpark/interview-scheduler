"""REST 외부 API 공통 호출 (ODsay, 카카오).

    call_api(ApiRequest(...), parse_error) → ApiResponse(data, cached)

TOOL_MODE 에 따라 (PLAN §3.1)
- live   : 캐시 확인 → 없으면 실호출 → 정상 응답이면 캐시 저장
- record : 픽스처가 있으면 그것을 쓰고, 없으면 live 처럼 호출해 픽스처로 저장 (오류 응답 포함)
- replay : 픽스처만 읽음. 없으면 FIXTURE_MISSING. 캐시·네트워크를 쓰지 않음

오류 해석은 API 마다 다르므로 parse_error(status, body) 를 받는다. 실호출과 재생이 같은 함수를 지난다.
UPSTREAM_ERROR·TIMEOUT 만 1회 재시도한다 (SPEC §4.2).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import requests

from app.config import Settings, ToolMode, get_settings
from app.schemas.tool import ErrorCode
from app.tools.base import ApiError
from app.tools.cache import FixtureStore, RawResponse, ResponseCache, make_key

log = logging.getLogger(__name__)

TIMEOUT_SEC = 10
RETRYABLE = {ErrorCode.UPSTREAM_ERROR, ErrorCode.TIMEOUT}

ErrorParser = Callable[[int, Any], "ApiError | None"]


@dataclass
class ApiRequest:
    api: str                     # "odsay" | "kakao" — 캐시·픽스처 폴더 이름
    endpoint: str                # 사람이 읽을 이름. 예) "searchPubTransPathT"
    url: str
    params: dict[str, Any]       # 캐시 키·픽스처에 들어가는 파라미터
    secret_params: dict[str, Any] = field(default_factory=dict)  # apiKey 등. 키·파일에 남기지 않음
    headers: dict[str, str] = field(default_factory=dict)        # 인증 헤더. 키·파일에 남기지 않음


@dataclass
class ApiResponse:
    data: Any
    cached: bool = False


def http_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> RawResponse:
    """실제 네트워크 호출. 테스트에서 이 함수를 바꿔 끼운다."""
    try:
        r = requests.get(url, params=params, headers=headers, timeout=TIMEOUT_SEC)
    except requests.Timeout as e:
        raise ApiError(ErrorCode.TIMEOUT, "외부 서비스 응답 시간이 초과되었습니다.") from e
    except requests.RequestException as e:
        raise ApiError(ErrorCode.UPSTREAM_ERROR, "외부 서비스에 연결할 수 없습니다.") from e
    try:
        body: Any = r.json()
    except ValueError:
        body = r.text[:500]
    return RawResponse(status=r.status_code, body=body)


def _interpret(raw: RawResponse, parse_error: ErrorParser) -> Any:
    err = parse_error(raw.status, raw.body)
    if err is not None:
        raise err
    if raw.status != 200 or not isinstance(raw.body, (dict, list)):
        raise ApiError(ErrorCode.UPSTREAM_ERROR, f"예상하지 못한 응답입니다 (HTTP {raw.status}).")
    return raw.body


def call_api(req: ApiRequest, parse_error: ErrorParser, settings: Settings | None = None) -> ApiResponse:
    s = settings or get_settings()
    key = make_key(req.api, req.endpoint, req.params)
    fixtures = FixtureStore(s.fixture_dir)

    if s.tool_mode in (ToolMode.REPLAY, ToolMode.RECORD):
        raw = fixtures.load(key)
        if raw is not None:  # record 도 이미 있는 픽스처는 다시 호출하지 않는다 (다시 받으려면 파일 삭제)
            return ApiResponse(_interpret(raw, parse_error), cached=True)
        if s.tool_mode is ToolMode.REPLAY:
            raise ApiError(ErrorCode.FIXTURE_MISSING, f"픽스처가 없습니다: {fixtures.path_for(key).name}")

    cache = ResponseCache(s.db_path, s.cache_ttl_hours, s.cache_ignore_expiry)
    hit = cache.get(key)
    if hit is not None:
        if s.tool_mode is ToolMode.RECORD:
            fixtures.save(key, req.params, RawResponse(200, hit))
        return ApiResponse(hit, cached=True)

    last: ApiError | None = None
    for attempt in range(2):
        try:
            raw = http_get(req.url, {**req.params, **req.secret_params}, req.headers)
            if s.tool_mode is ToolMode.RECORD:
                fixtures.save(key, req.params, raw)
            data = _interpret(raw, parse_error)
        except ApiError as e:
            last = e
            if e.code in RETRYABLE and attempt == 0:
                log.info("%s %s 재시도: %s", req.api, req.endpoint, e)
                continue
            raise
        cache.set(key, req.api, data)
        return ApiResponse(data)
    raise last  # pragma: no cover - 루프가 항상 return/raise 함
