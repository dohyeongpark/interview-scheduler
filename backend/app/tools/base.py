"""Tool 공통: 실패 예외와 ToolResult 변환 (SPEC §4.1, NFR-03).

Tool 내부에서는 ApiError 를 던지고, 밖으로는 safe_tool 이 ToolResult 로 바꿔서 답한다.
- 입력 검증 실패(pydantic ValidationError) → INVALID_INPUT
- 예상하지 못한 예외 → UPSTREAM_ERROR. 메시지에 키·경로·스택 트레이스를 넣지 않는다 (NFR-02).
"""
from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, ParamSpec

from pydantic import ValidationError

from app.schemas.tool import ErrorCode, ToolResult

log = logging.getLogger(__name__)
P = ParamSpec("P")


class ApiError(Exception):
    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None):
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.details = details


def require_key(value: str, env_name: str) -> str:
    if not value:
        raise ApiError(ErrorCode.MISSING_API_KEY, f"{env_name} 가 설정되지 않았습니다. backend/.env 를 확인하세요.")
    return value


def _validation_message(e: ValidationError) -> str:
    parts = []
    for err in e.errors():
        loc = ".".join(str(x) for x in err["loc"]) or "입력"
        parts.append(f"{loc}: {err['msg']}")
    return "입력값이 올바르지 않습니다 — " + "; ".join(parts)


def safe_tool(fn: Callable[P, ToolResult]) -> Callable[P, ToolResult]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> ToolResult:
        try:
            return fn(*args, **kwargs)
        except ApiError as e:
            return ToolResult.failure(e.code, e.message, e.details)
        except ValidationError as e:
            return ToolResult.failure(ErrorCode.INVALID_INPUT, _validation_message(e))
        except Exception:  # noqa: BLE001 - Tool 은 예외를 밖으로 던지지 않는다
            log.exception("tool %s 예상 못 한 오류", fn.__name__)
            return ToolResult.failure(ErrorCode.UPSTREAM_ERROR, "외부 서비스 처리 중 오류가 발생했습니다.")

    return wrapper
