"""Tests for /api/models endpoints: listing, switching, key management, and no key leaks."""

import pytest
from fastapi.testclient import TestClient

from app.llm.providers import AnthropicProvider, OllamaProvider, OpenAIProvider
from app.main import app


@pytest.fixture
def client():
    from app.services.auth import get_auth_service

    svc = get_auth_service()
    if svc.is_setup_complete():
        token = svc.login("owner@friday.local", "test-password-123", "pytest")["token"]
    else:
        token = svc.signup("owner@friday.local", "test-password-123", "pytest")["token"]
    return TestClient(
        app,
        client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1",
        headers={"host": "127.0.0.1", "authorization": f"Bearer {token}"},
    )


def test_list_models_defaults_to_local_active(client):
    response = client.get("/api/models")
    assert response.status_code == 200
    models = response.json()
    active = [m for m in models if m["active"]]
    assert len(active) == 1
    assert active[0]["id"] == "local-qwen"
    assert active[0]["key_set"] is True

    claude = next(m for m in models if m["id"] == "claude-opus-5-6")
    assert claude["key_set"] is False


def test_selecting_cloud_model_without_key_returns_model_key_missing(client, state):
    response = client.put("/api/models/active", json={"model_id": "claude-opus-5-6"})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error"] == "model_key_missing"
    assert state.selector.active().id == "local-qwen"
    assert isinstance(state.client, OllamaProvider)


def test_set_key_switch_model_and_delete_key(client, state):
    secret = "sk-ant-super-secret-value"
    put_res = client.put("/api/models/claude-opus-5-6/key", json={"api_key": secret})
    assert put_res.status_code == 200
    assert put_res.json() == {
        "model_id": "claude-opus-5-6",
        "provider": "anthropic",
        "key_set": True,
    }
    assert secret not in put_res.text

    switch_res = client.put("/api/models/active", json={"model_id": "claude-opus-5-6"})
    assert switch_res.status_code == 200
    assert switch_res.json()["active"] is True
    assert isinstance(state.client, AnthropicProvider)
    assert secret not in switch_res.text

    # Listing models also never leaks the key
    list_res = client.get("/api/models?provider=anthropic&include_deprecated=false")
    assert list_res.status_code == 200
    assert secret not in list_res.text
    assert all(m["key_set"] is True for m in list_res.json())

    del_res = client.delete("/api/models/claude-opus-5-6/key")
    assert del_res.status_code == 200
    assert del_res.json()["key_set"] is False


def test_openai_model_switch_builds_openai_provider(client, state):
    client.put("/api/models/gpt-6-luna/key", json={"api_key": "sk-openai-test"})
    res = client.put("/api/models/active", json={"model_id": "gpt-6-luna"})
    assert res.status_code == 200
    assert isinstance(state.client, OpenAIProvider)
    assert state.client.request_options == {"reasoning_effort": "none"}


def test_unknown_model_returns_404(client):
    assert client.put("/api/models/active", json={"model_id": "nope"}).status_code == 404
    assert client.put("/api/models/nope/key", json={"api_key": "k"}).status_code == 404
    assert client.delete("/api/models/nope/key").status_code == 404
