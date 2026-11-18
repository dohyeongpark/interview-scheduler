import pytest
from pydantic import ValidationError

from app.schemas.tool import ErrorCode, ToolResult


def test_success_shape():
    r = ToolResult.success({"places": []}, cached=True, basis="평일 시간표")
    assert r.model_dump(exclude_none=True) == {
        "ok": True,
        "data": {"places": []},
        "meta": {"cached": True, "basis": "평일 시간표"},
    }


def test_failure_shape():
    r = ToolResult.failure(ErrorCode.NO_RESULT, "검색 결과가 없습니다")
    dumped = r.model_dump(mode="json", exclude_none=True)
    assert dumped["ok"] is False
    assert dumped["error"] == {"code": "NO_RESULT", "message": "검색 결과가 없습니다"}


def test_inconsistent_result_rejected():
    with pytest.raises(ValidationError):
        ToolResult(ok=False)
    with pytest.raises(ValidationError):
        ToolResult(ok=True, error={"code": "NO_RESULT", "message": "x"})


def test_error_code_policy():
    assert ErrorCode.NO_RESULT.replannable
    assert ErrorCode.NO_SERVICE.replannable
    assert not ErrorCode.AUTH_FAILED.replannable
    assert ErrorCode.AMBIGUOUS.asks_user
    assert not ErrorCode.NO_RESULT.asks_user
