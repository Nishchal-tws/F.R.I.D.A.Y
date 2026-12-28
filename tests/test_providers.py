"""Unit tests for OllamaProvider, AnthropicProvider, and OpenAIProvider using httpx.MockTransport."""

import json
from pathlib import Path

import httpx
import pytest

from app.core.config import ModelSettings
from app.llm.providers import (
    AnthropicProvider,
    ModelKeyMissing,
    OllamaProvider,
    OpenAIProvider,
    ProviderError,
    Response,
    ToolCall,
)

SAMPLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }
]


# --- OllamaProvider ----------------------------------------------------------------------

async def test_ollama_provider_parses_text_and_tool_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "Checking file",
                    "tool_calls": [
                        {"function": {"name": "read_file", "arguments": {"path": "README.md"}}}
                    ],
                }
            },
        )

    settings = ModelSettings(workspace=Path("."))
    provider = OllamaProvider(settings, transport=httpx.MockTransport(handler))
    reply = await provider.chat([{"role": "user", "content": "hi"}], tools=SAMPLE_TOOLS)

    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert isinstance(reply, Response)
    assert reply.text == "Checking file"
    assert reply.tool_calls == [ToolCall(id="ollama_call_0", name="read_file", arguments={"path": "README.md"})]


async def test_ollama_provider_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    provider = OllamaProvider(ModelSettings(workspace=Path(".")), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="Ollama chat request failed"):
        await provider.chat([{"role": "user", "content": "hi"}])


# --- AnthropicProvider -------------------------------------------------------------------

def test_anthropic_provider_rejects_blank_key():
    with pytest.raises(ModelKeyMissing):
        AnthropicProvider("   ", "claude-opus-5-6")


async def test_anthropic_provider_translates_messages_tools_and_tool_results():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "Let me read that."},
                    {"type": "tool_use", "id": "toolu_123", "name": "read_file", "input": {"path": "a.py"}},
                ]
            },
        )

    provider = AnthropicProvider(
        "sk-ant-test",
        "claude-opus-5-6",
        transport=httpx.MockTransport(handler),
    )
    messages = [
        {"role": "system", "content": "You are FRIDAY."},
        {"role": "user", "content": "Read a.py"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "toolu_0", "function": {"name": "read_file", "arguments": {"path": "a.py"}}}],
        },
        {"role": "tool", "tool_call_id": "toolu_0", "content": "print(1)"},
    ]
    reply = await provider.chat(messages, tools=SAMPLE_TOOLS)

    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "sk-ant-test"
    assert seen["body"]["system"] == "You are FRIDAY."
    assert seen["body"]["tools"][0]["input_schema"]["required"] == ["path"]
    assert seen["body"]["messages"][-1]["content"][0]["type"] == "tool_result"
    assert seen["body"]["messages"][-1]["content"][0]["tool_use_id"] == "toolu_0"
    assert reply.text == "Let me read that."
    assert reply.tool_calls == [ToolCall(id="toolu_123", name="read_file", arguments={"path": "a.py"})]


async def test_anthropic_provider_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid api key")

    provider = AnthropicProvider("sk-ant-bad", "claude-opus-5-6", transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="Anthropic API error \\(401\\)"):
        await provider.chat([{"role": "user", "content": "hi"}])


# --- OpenAIProvider ----------------------------------------------------------------------

def test_openai_provider_rejects_blank_key():
    with pytest.raises(ModelKeyMissing):
        OpenAIProvider("", "gpt-6.3-astra")


async def test_openai_provider_sends_request_options_and_parses_tool_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": json.dumps({"path": "README.md"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    provider = OpenAIProvider(
        "sk-openai-test",
        "gpt-6-luna",
        max_tokens=256,
        request_options={"reasoning_effort": "none"},
        transport=httpx.MockTransport(handler),
    )
    reply = await provider.chat([{"role": "user", "content": "hi"}], tools=SAMPLE_TOOLS)

    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["headers"]["authorization"] == "Bearer sk-openai-test"
    assert seen["body"]["max_completion_tokens"] == 256
    assert "max_tokens" not in seen["body"]
    assert seen["body"]["reasoning_effort"] == "none"
    assert reply.tool_calls == [ToolCall(id="call_abc", name="read_file", arguments={"path": "README.md"})]


async def test_openai_provider_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limit")

    provider = OpenAIProvider("sk-openai-test", "gpt-6.3-astra", transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="OpenAI API error \\(429\\)"):
        await provider.chat([{"role": "user", "content": "hi"}])
