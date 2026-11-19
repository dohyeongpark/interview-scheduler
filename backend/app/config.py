"""환경 변수 설정 (NFR-01, PLAN §1.1·§3.1).

- 값은 backend/.env 에서 읽는다. 모델 이름·엔드포인트·키를 코드에 하드코딩하지 않는다.
- 외부 API 키가 비어 있어도 설정 로딩은 실패하지 않는다. 해당 Tool 이 MISSING_API_KEY 로 답한다.
- LLM 설정은 서버 시작 때 validate_llm() 으로 확인한다 (비어 있으면 시작 실패).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Seoul")

LLM_TASK_ENV = {
    "extract": "EXTRACT_MODEL",  # 메일 분류 + 면접 정보 추출
    "chat": "CHAT_MODEL",        # 의도 분류, 자연어 조정 → 제약 변환
    "plan": "PLAN_MODEL",        # 작업 계획·재계획, 동선 안 선택·설명
}


class ConfigError(RuntimeError):
    """필수 설정이 없거나 형식이 잘못됨."""


class ScheduleBackend(str, Enum):
    LOCAL = "local"    # SQLite schedule_events (FR-23 1단계)
    GOOGLE = "google"  # Google Calendar primary


class ToolMode(str, Enum):
    LIVE = "live"      # 실호출 + 캐시
    RECORD = "record"  # 실호출 후 픽스처 저장
    REPLAY = "replay"  # 픽스처만 읽음


@dataclass(frozen=True)
class Settings:
    """키 필드는 repr 에서 뺀다 — 예외 메시지·테스트 실패 출력·로그에 키가 남지 않게 (NFR-01, NFR-02)."""

    llm_base_url: str
    llm_api_key: str = field(repr=False)
    extract_model: str
    chat_model: str
    plan_model: str

    odsay_api_key: str = field(repr=False)
    kakao_rest_api_key: str = field(repr=False)
    google_credentials_file: Path
    google_token_file: Path
    schedule_backend: ScheduleBackend

    tool_mode: ToolMode
    cache_ttl_hours: int
    cache_ignore_expiry: bool

    db_path: Path
    fixture_dir: Path

    # 스크린샷 글자 옮겨 적기 (선택). 비우면 EXTRACT_MODEL 을 쓴다 — 필수 LLM 변수에 넣지 않음
    vision_model: str = ""

    # Google 웹 OAuth (/api/auth/google/start·callback). 웹 애플리케이션 클라이언트 (최상위 키 'web')
    google_web_client_file: Path = BACKEND_DIR / "secrets/google_web_client.json"
    google_redirect_uri: str = "http://localhost:8000/api/auth/google/callback"
    google_auth_done_url: str = "/#/settings"   # 연결 후 이동할 곳 (설정 화면)

    # 지도(카카오맵 JavaScript SDK). 브라우저 코드에 들어가는 공개용 키 — 카카오 콘솔의 웹 도메인 등록이 보호 수단
    kakao_js_key: str = field(default="", repr=False)

    @property
    def vision_model_name(self) -> str:
        return self.vision_model or self.extract_model

    def model_for(self, task: str) -> str:
        if task not in LLM_TASK_ENV:
            raise ConfigError(f"알 수 없는 LLM 작업: {task} (가능: {', '.join(LLM_TASK_ENV)})")
        return getattr(self, LLM_TASK_ENV[task].lower())

    def missing_llm_vars(self) -> list[str]:
        names = ["LLM_BASE_URL", "LLM_API_KEY", *LLM_TASK_ENV.values()]
        return [n for n in names if not getattr(self, n.lower())]

    def validate_llm(self) -> None:
        missing = self.missing_llm_vars()
        if missing:
            raise ConfigError(f"LLM 설정이 비어 있습니다: {', '.join(missing)} (backend/.env 확인)")


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _path(name: str, default: str) -> Path:
    p = Path(_str(name) or default)
    return p if p.is_absolute() else BACKEND_DIR / p


def _int(name: str, default: int) -> int:
    raw = _str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as e:
        raise ConfigError(f"{name} 은 정수여야 합니다: {raw!r}") from e


def _bool(name: str) -> bool:
    return _str(name).lower() in {"1", "true", "yes", "on"}


def load_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or BACKEND_DIR / ".env", override=False)

    mode_raw = _str("TOOL_MODE", "live").lower()
    try:
        tool_mode = ToolMode(mode_raw)
    except ValueError as e:
        raise ConfigError(f"TOOL_MODE 는 live|record|replay 중 하나여야 합니다: {mode_raw!r}") from e
    backend_raw = _str("SCHEDULE_BACKEND", "local").lower()
    try:
        schedule_backend = ScheduleBackend(backend_raw)
    except ValueError as e:
        raise ConfigError(f"SCHEDULE_BACKEND 는 local|google 중 하나여야 합니다: {backend_raw!r}") from e

    return Settings(
        llm_base_url=_str("LLM_BASE_URL"),
        llm_api_key=_str("LLM_API_KEY"),
        extract_model=_str("EXTRACT_MODEL"),
        chat_model=_str("CHAT_MODEL"),
        plan_model=_str("PLAN_MODEL"),
        odsay_api_key=_str("ODSAY_API_KEY"),
        kakao_rest_api_key=_str("KAKAO_REST_API_KEY"),
        google_credentials_file=_path("GOOGLE_CREDENTIALS_FILE", "secrets/credentials.json"),
        google_token_file=_path("GOOGLE_TOKEN_FILE", "secrets/token.json"),
        schedule_backend=schedule_backend,
        tool_mode=tool_mode,
        cache_ttl_hours=_int("CACHE_TTL_HOURS", 24),
        cache_ignore_expiry=_bool("CACHE_IGNORE_EXPIRY"),
        db_path=_path("DB_PATH", "data/app.db"),
        fixture_dir=_path("FIXTURE_DIR", "tests/fixtures"),
        vision_model=_str("VISION_MODEL"),
        google_web_client_file=_path("GOOGLE_WEB_CLIENT_FILE", "secrets/google_web_client.json"),
        google_redirect_uri=_str("GOOGLE_REDIRECT_URI", "http://localhost:8000/api/auth/google/callback"),
        google_auth_done_url=_str("GOOGLE_AUTH_DONE_URL", "/#/settings"),
        kakao_js_key=_str("KAKAO_JS_KEY"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
