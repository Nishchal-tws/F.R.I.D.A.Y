"""The local-only guarantee is the project's headline privacy claim.

These tests hold the line described in docs/LOCAL_AI.md.
"""

import pytest

from app.core.config import model_settings, validate_local_only_configuration
from app.llm.client import OllamaClient


@pytest.mark.parametrize(
    "base_url",
    ["http://127.0.0.1:11434", "http://localhost:11434", "http://[::1]:11434"],
)
def test_loopback_endpoints_are_accepted(monkeypatch, base_url):
    monkeypatch.setattr(model_settings, "ollama_base_url", base_url)
    validate_local_only_configuration()


@pytest.mark.parametrize(
    "base_url",
    [
        "http://10.0.0.5:11434",
        "https://api.example.com",
        "http://ollama.internal:11434",
        "http://127.0.0.1.evil.com:11434",
    ],
)
def test_remote_endpoints_are_rejected(monkeypatch, base_url):
    monkeypatch.setattr(model_settings, "ollama_base_url", base_url)
    with pytest.raises(RuntimeError, match="local-only"):
        validate_local_only_configuration()


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "qwen3-coder:480b-cloud"])
def test_cloud_model_names_are_rejected(monkeypatch, model):
    monkeypatch.setattr(model_settings, "ollama_model", model)
    with pytest.raises(RuntimeError, match="local-only"):
        validate_local_only_configuration()


def test_the_guard_checks_the_settings_it_is_given():
    """The global settings are local, but an explicitly passed remote config is still refused."""
    remote = model_settings.model_copy(update={"ollama_base_url": "https://api.example.com"})
    with pytest.raises(RuntimeError, match="local-only"):
        validate_local_only_configuration(remote)


def test_client_refuses_to_construct_against_a_remote_endpoint():
    """The guard runs in OllamaClient.__init__, so a remote client cannot exist."""
    remote = model_settings.model_copy(update={"ollama_base_url": "https://api.example.com"})
    with pytest.raises(RuntimeError, match="local-only"):
        OllamaClient(remote)


def test_client_refuses_a_cloud_model():
    cloud = model_settings.model_copy(update={"ollama_model": "gpt-oss:120b-cloud"})
    with pytest.raises(RuntimeError, match="local-only"):
        OllamaClient(cloud)
