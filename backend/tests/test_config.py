from pathlib import Path

import pytest

from app.config import BACKEND_DIR, ConfigError, ToolMode, load_settings

NO_ENV_FILE = Path("does-not-exist.env")
LLM_VARS = ["LLM_BASE_URL", "LLM_API_KEY", "EXTRACT_MODEL", "CHAT_MODEL", "PLAN_MODEL"]


@pytest.fixture
def clean_llm_env(monkeypatch):
    for name in LLM_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_defaults_without_llm_values(clean_llm_env):
    s = load_settings(NO_ENV_FILE)
    assert s.tool_mode is ToolMode.REPLAY  # conftest
    assert s.cache_ttl_hours == 24
    assert s.fixture_dir == BACKEND_DIR / "tests" / "fixtures"
    assert set(s.missing_llm_vars()) == set(LLM_VARS)
    with pytest.raises(ConfigError):
        s.validate_llm()


def test_model_per_task(clean_llm_env):
    env = {
        "LLM_BASE_URL": "https://example.invalid/v1",
        "LLM_API_KEY": "test-key",
        "EXTRACT_MODEL": "model-extract",
        "CHAT_MODEL": "model-chat",
        "PLAN_MODEL": "model-plan",
    }
    for k, v in env.items():
        clean_llm_env.setenv(k, v)
    s = load_settings(NO_ENV_FILE)
    s.validate_llm()
    assert s.model_for("extract") == "model-extract"
    assert s.model_for("chat") == "model-chat"
    assert s.model_for("plan") == "model-plan"
    with pytest.raises(ConfigError):
        s.model_for("respond")


def test_get_llm_uses_env_model(clean_llm_env):
    from app.agents.llm import get_llm

    clean_llm_env.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    clean_llm_env.setenv("LLM_API_KEY", "test-key")
    clean_llm_env.setenv("EXTRACT_MODEL", "model-extract")
    clean_llm_env.setenv("CHAT_MODEL", "model-chat")
    clean_llm_env.setenv("PLAN_MODEL", "model-plan")
    llm = get_llm("plan")  # 객체 생성만, 네트워크 호출 없음
    assert llm.model_name == "model-plan"


def test_repr_hides_keys(monkeypatch):
    for name in ("LLM_API_KEY", "ODSAY_API_KEY", "KAKAO_REST_API_KEY"):
        monkeypatch.setenv(name, f"KEYVALUE-{name}")
    text = repr(load_settings(NO_ENV_FILE))
    assert "KEYVALUE" not in text
    assert "llm_api_key" not in text


def test_invalid_tool_mode(monkeypatch):
    monkeypatch.setenv("TOOL_MODE", "mock")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_relative_paths_resolve_from_backend(monkeypatch):
    monkeypatch.setenv("DB_PATH", "data/x.db")
    assert load_settings(NO_ENV_FILE).db_path == BACKEND_DIR / "data" / "x.db"
