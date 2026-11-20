"""작업별 LLM 클라이언트 (PLAN §1.1).

get_llm("extract" | "chat" | "plan") → ChatOpenAI. 엔드포인트·키·모델은 모두 환경 변수에서 읽는다.
GMS(개발)와 OpenAI API(제출)는 LLM_BASE_URL·LLM_API_KEY 만 바꿔 전환한다.
"""
from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Literal

from app.config import get_settings

if TYPE_CHECKING:
    from langchain_openai import ChatOpenAI

LLMTask = Literal["extract", "chat", "plan"]


def provider_headers(base_url: str, api_key: str) -> dict[str, str] | None:
    """Claude(api.anthropic.com) 경로는 GMS 가 Authorization 이 아니라 x-api-key 에서 키를 찾는다 (401 "GMS key not found", 2026-11-20 확인)."""
    if "anthropic" in (base_url or ""):
        return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    return None


@lru_cache(maxsize=None)
def get_llm(task: LLMTask) -> "ChatOpenAI":
    from langchain_openai import ChatOpenAI

    settings = get_settings()
    settings.validate_llm()
    # temperature 는 지정하지 않는다: GMS 의 gpt-6 계열은 기본값(1)만 받고 0 을 주면 400 (2026-11-18 확인).
    # 출력 일관성은 구조화 출력(JSON 스키마 강제) + 코드 검증으로 맞춘다.
    return ChatOpenAI(
        model=settings.model_for(task),
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=60,
        max_retries=1,
        default_headers=provider_headers(settings.llm_base_url, settings.llm_api_key),
    )
