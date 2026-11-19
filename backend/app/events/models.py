"""실행 이벤트 모델 (SPEC §6.1, FR-12).

payload 는 발행 시점에 JSON 값(dict/list/str/int/float/bool/None)으로 정리한다.
- datetime/date → ISO 문자열, pydantic 모델 → model_dump(mode="json"), Enum → value
- 비밀 값 키(api_key, token 등)는 "***" 로 가린다
- 메일 본문 키(body, body_excerpt, raw)는 길이만 남긴다 (SPEC §5.5: 메일 본문 전체는 보관하지 않음)
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.config import TZ


class EventType(str, Enum):
    NODE_START = "node_start"
    NODE_END = "node_end"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    LLM_DECISION = "llm_decision"
    REPLAN = "replan"
    ERROR = "error"


SECRET_KEYS = {"api_key", "apikey", "access_token", "refresh_token", "token", "id_token", "authorization",
               "password", "secret", "client_secret", "llm_api_key", "kakao_rest_api_key", "odsay_api_key"}
TEXT_KEYS = {"body", "body_excerpt", "raw", "raw_text", "notice_text"}
MASK = "***"


def new_session_id() -> str:
    return f"s_{uuid.uuid4().hex[:12]}"


def new_run_id() -> str:
    return f"r_{uuid.uuid4().hex[:12]}"


def now_kst() -> datetime:
    return datetime.now(TZ)


def to_json_value(value: Any, _key: str | None = None) -> Any:
    """payload 를 JSON 값으로 정리하면서 비밀 값·메일 본문을 가린다."""
    if _key is not None:
        k = _key.lower()
        if k in SECRET_KEYS:
            return MASK
        if k in TEXT_KEYS and isinstance(value, str):
            return f"<본문 {len(value)}자 생략>"
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return to_json_value(value.value)
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=TZ)).astimezone(TZ).isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return to_json_value(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): to_json_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_json_value(v) for v in value]
    return str(value)


class Event(BaseModel):
    """발행된 이벤트. 만든 뒤에는 바꾸지 않는다."""
    model_config = ConfigDict(frozen=True)

    session_id: str
    run_id: str
    seq: int = Field(ge=1)
    ts: datetime
    type: EventType
    node: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        """execution_logs 한 행 / API 응답용."""
        return {"session_id": self.session_id, "run_id": self.run_id, "seq": self.seq,
                "ts": self.ts.isoformat(timespec="seconds"), "type": self.type.value, "node": self.node,
                "payload": self.payload}
