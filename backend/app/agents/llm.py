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


@lru_cache(maxsize=None)
def get_llm(task: LLMTask) -> "ChatOpenAI":
    from langchain_openai import ChatOpenAI

    settings = get_settings()
    settings.validate_llm()
    return ChatOpenAI(
        model=settings.model_for(task),
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        temperature=0,
        timeout=30,
        max_retries=1,
    )
