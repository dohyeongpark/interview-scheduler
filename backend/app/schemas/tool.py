"""Tool 공통 응답 형식 (SPEC §4.1) 과 실패 코드 (SPEC §4.2).

모든 Tool 은 예외를 밖으로 던지지 않고 ToolResult 로 답한다.
    {"ok": true,  "data": {...}, "meta": {"cached": true, "basis": "평일 시간표"}}
    {"ok": false, "error": {"code": "NO_RESULT", "message": "..."}}
"""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"        # 필수 인자 누락·형식 오류 → 되묻기
    MISSING_API_KEY = "MISSING_API_KEY"    # 키 없음 → 설정 안내
    AUTH_FAILED = "AUTH_FAILED"            # 키 오류·OAuth 만료 → 재연결 안내
    NO_RESULT = "NO_RESULT"                # 검색 결과 없음 → 재계획 가능
    AMBIGUOUS = "AMBIGUOUS"                # 장소 후보 여러 개 → 되묻기
    NO_SERVICE = "NO_SERVICE"              # 해당 구간 운행 없음 → 다른 수단
    NO_FARE = "NO_FARE"                    # 시각은 있으나 요금 없음 → 판단 보류
    RATE_LIMITED = "RATE_LIMITED"          # 호출 한도 초과
    UPSTREAM_ERROR = "UPSTREAM_ERROR"      # 외부 서버 오류 (1회 재시도 후 안내)
    TIMEOUT = "TIMEOUT"
    NO_INDEX = "NO_INDEX"                  # RAG 색인 없음 (확장)
    NOT_FOUND = "NOT_FOUND"                # 계획·일정 ID 없음 (확장)
    FIXTURE_MISSING = "FIXTURE_MISSING"    # replay 모드에서 픽스처 없음 (PLAN §3.1, 테스트 전용)

    @property
    def replannable(self) -> bool:
        """judge 가 이 실패를 재계획 사유로 쓸 수 있는가 (SPEC §4.2, §5.4)."""
        return self in {ErrorCode.NO_RESULT, ErrorCode.NO_SERVICE}

    @property
    def asks_user(self) -> bool:
        """Tool 을 더 부르지 않고 사용자에게 되묻거나 안내해야 하는가."""
        return self in {
            ErrorCode.INVALID_INPUT,
            ErrorCode.MISSING_API_KEY,
            ErrorCode.AUTH_FAILED,
            ErrorCode.AMBIGUOUS,
            ErrorCode.RATE_LIMITED,
        }


class ToolError(BaseModel):
    code: ErrorCode
    message: str
    details: dict[str, Any] | None = None  # 되묻기에 필요한 값. 예) AMBIGUOUS 의 candidates


class LatLng(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ToolMeta(BaseModel):
    cached: bool = False
    basis: str | None = None   # 요청 기준과 실제 조회 기준이 다를 때 (FR-02)


class ToolResult(BaseModel):
    ok: bool
    data: dict[str, Any] | None = None
    meta: ToolMeta = Field(default_factory=ToolMeta)
    error: ToolError | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "ToolResult":
        if self.ok and self.error is not None:
            raise ValueError("ok=true 인데 error 가 있습니다")
        if not self.ok and self.error is None:
            raise ValueError("ok=false 인데 error 가 없습니다")
        return self

    @classmethod
    def success(cls, data: dict[str, Any], *, cached: bool = False, basis: str | None = None) -> "ToolResult":
        return cls(ok=True, data=data, meta=ToolMeta(cached=cached, basis=basis))

    @classmethod
    def failure(cls, code: ErrorCode, message: str, details: dict[str, Any] | None = None) -> "ToolResult":
        return cls(ok=False, error=ToolError(code=code, message=message, details=details))
