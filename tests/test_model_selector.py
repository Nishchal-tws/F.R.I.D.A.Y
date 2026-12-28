"""Unit tests for ModelRegistry, EnvKeyStore, ModelSelector, and active_model persistence."""

import json
from pathlib import Path

import pytest

from app.core.config import ModelSettings
from app.llm.keys import EnvKeyStore, InMemoryKeyStore, ModelSelector
from app.llm.providers import (
    AnthropicProvider,
    ModelEntry,
    ModelKeyMissing,
    ModelRegistry,
    OllamaProvider,
    OpenAIProvider,
)
from app.llm.state.state_manager import ModelStateManager


# --- ModelRegistry -----------------------------------------------------------------------

def test_registry_rejects_duplicate_ids():
    entry = ModelEntry("dup", "Dup", "openai", "gpt-6.3-astra", requires_key=True, is_local=False)
    with pytest.raises(ValueError, match="Duplicate model id"):
        ModelRegistry([entry, entry], default_id="dup")


def test_registry_filters_by_provider_and_deprecation():
    reg = ModelRegistry.default()
    all_openai = reg.list_models(provider="openai", include_deprecated=True)
    active_openai = reg.list_models(provider="openai", include_deprecated=False)
    assert len(all_openai) > len(active_openai) > 0
    assert all(m.provider == "openai" for m in all_openai)
    assert all(not m.deprecated for m in active_openai)


def test_registry_from_json(tmp_path):
    cfg = tmp_path / "models.json"
    cfg.write_text(
        json.dumps(
            {
                "default": "local-qwen",
                "models": [
                    {"id": "local-qwen", "label": "Local", "provider": "ollama", "model": "qwen2.5:7b"},
                    {"id": "claude", "label": "Claude", "provider": "anthropic", "model": "claude-opus-5-6"},
                ],
            }
        ),
        encoding="utf-8",
    )
    reg = ModelRegistry.from_json(cfg)
    assert reg.active().id == "local-qwen"
    assert reg.get("claude").requires_key is True


# --- EnvKeyStore -------------------------------------------------------------------------

def test_env_key_store_persists_and_preserves_unrelated_lines(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# header comment\nOTHER_VAR=keep\nANTHROPIC_API_KEY=\n", encoding="utf-8")
    environ: dict[str, str] = {}
    store = EnvKeyStore(env_file=env_file, environ=environ)

    assert not store.has_key("anthropic")
    store.set_key("anthropic", "sk-ant-123")
    assert store.has_key("anthropic")
    assert environ["ANTHROPIC_API_KEY"] == "sk-ant-123"

    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert "# header comment" in lines
    assert "OTHER_VAR=keep" in lines
    assert "ANTHROPIC_API_KEY=sk-ant-123" in lines

    assert store.delete_key("anthropic") is True
    assert not store.has_key("anthropic")
    assert "ANTHROPIC_API_KEY" not in env_file.read_text(encoding="utf-8")


# --- ModelSelector -----------------------------------------------------------------------

def test_selector_refuses_missing_key_without_changing_active_model():
    reg = ModelRegistry.default()
    store = InMemoryKeyStore()
    selector = ModelSelector(reg, store, ModelSettings(workspace=Path(".")))

    with pytest.raises(ModelKeyMissing) as exc_info:
        selector.set_active("claude-opus-5-6")

    assert exc_info.value.code == "model_key_missing"
    assert selector.active().id == "local-qwen"
    assert isinstance(selector.resolve(), OllamaProvider)


def test_selector_resolves_anthropic_and_openai_when_keys_are_present():
    reg = ModelRegistry.default()
    store = InMemoryKeyStore({"anthropic": "sk-ant", "openai": "sk-openai"})
    selector = ModelSelector(reg, store, ModelSettings(workspace=Path(".")))

    selector.set_active("claude-opus-5-6")
    assert isinstance(selector.resolve(), AnthropicProvider)

    selector.set_active("gpt-6-luna")
    provider = selector.resolve()
    assert isinstance(provider, OpenAIProvider)
    assert provider.request_options == {"reasoning_effort": "none"}


# --- Persistence across restarts ---------------------------------------------------------

def test_active_model_persists_across_state_manager_restarts(memory_paths, memory):
    config_path = memory_paths / "persist_config.json"
    config_path.write_text(
        json.dumps({"workspace": str(memory_paths), "ollama_model": "test-model"}),
        encoding="utf-8",
    )
    key_store = InMemoryKeyStore({"anthropic": "sk-ant-persist"})

    first = ModelStateManager(config_path=config_path, memory=memory, key_store=key_store)
    try:
        first.set_active_model("claude-opus-5-6")
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        assert saved["active_model"] == "claude-opus-5-6"
    finally:
        first.shutdown()

    # Restart with the same config file and key store: active model is restored
    second = ModelStateManager(config_path=config_path, memory=memory, key_store=key_store)
    try:
        assert second.selector.active().id == "claude-opus-5-6"
        assert isinstance(second.client, AnthropicProvider)
    finally:
        second.shutdown()

    # Restart without the key: falls back safely to local-qwen instead of crashing boot
    third = ModelStateManager(config_path=config_path, memory=memory, key_store=InMemoryKeyStore())
    try:
        assert third.selector.active().id == "local-qwen"
        assert isinstance(third.client, OllamaProvider)
    finally:
        third.shutdown()
