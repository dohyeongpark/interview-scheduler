"""API 오류 응답 (NFR-02): {"error": {"code", "message", ...}} 만 돌려준다. 키·스택 트레이스·원본 예외 문구는 넣지 않는다."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)


class ApiProblem(Exception):
    """라우터가 던지는 안내용 오류. message 는 사용자에게 그대로 보여도 되는 문장만."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message, self.extra = status, code, message, extra


def problem(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, **extra}})


HTTP_CODES = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED",
              409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE", 415: "UNSUPPORTED_MEDIA_TYPE", 422: "INVALID_INPUT"}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiProblem)
    async def _api_problem(request: Request, e: ApiProblem) -> JSONResponse:
        return problem(e.status, e.code, e.message, **e.extra)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, e: RequestValidationError) -> JSONResponse:
        fields = [".".join(str(x) for x in err.get("loc", ()) if x != "body") for err in e.errors()]
        return problem(422, "INVALID_INPUT", "요청 형식이 올바르지 않습니다.", fields=[f for f in fields if f])

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, e: StarletteHTTPException) -> JSONResponse:
        msg = e.detail if isinstance(e.detail, str) else "요청을 처리할 수 없습니다."
        return problem(e.status_code, HTTP_CODES.get(e.status_code, "HTTP_ERROR"), msg)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception) -> JSONResponse:
        log.error("unhandled %s on %s %s", type(e).__name__, request.method, request.url.path)   # 내용은 남기지 않음
        return problem(500, "INTERNAL_ERROR", "서버에서 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
