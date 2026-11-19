"""구조화 출력 호출 + 1회 재시도 (PLAN §1.1). analyze·plan 공용.

1차 json_schema(strict) → 스키마 불일치면 function_calling 으로 1회 재시도 → 그래도 안 되면 LLMUnparsed.
재시도·포기는 llm_decision 이벤트로 남긴다. 네트워크·인증 오류는 재시도하지 않고 그대로 던진다.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

SCHEMA_REJECTIONS = {"BadRequestError", "UnprocessableEntityError", "ValidationError", "OutputParserException"}


class LLMUnparsed(Exception):
    """두 번 시도해도 스키마에 맞는 출력을 받지 못함."""


def structured_call(llm: Any, schema: type[BaseModel], messages: list[tuple[str, str]], emitter: Any, node: str,
                    label: str) -> BaseModel:
    attempts = (("json_schema", {"strict": True}), ("function_calling", {}))
    last = ""
    for i, (method, kw) in enumerate(attempts):
        try:
            out = llm.with_structured_output(schema, method=method, include_raw=True, **kw).invoke(messages)
        except Exception as e:  # noqa: BLE001 — 스키마 미지원 등 요청 거부만 재시도 사유로 본다
            if type(e).__name__ not in SCHEMA_REJECTIONS:
                raise
            out, last = None, type(e).__name__
        if isinstance(out, dict):
            parsed = out.get("parsed")
            if isinstance(parsed, schema):
                return parsed
            last = type(out.get("parsing_error")).__name__ if out.get("parsing_error") else "파싱 결과 없음"
        if i == 0:
            emitter.llm_decision(node, "재시도", f"{label} 출력이 스키마와 맞지 않음 ({last})", method="function_calling")
    emitter.llm_decision(node, "사용자 확인", f"{label} 출력을 두 번 받지 못함 ({last})")
    raise LLMUnparsed(label)
