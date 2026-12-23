from __future__ import annotations

import json

import httpx

from app.core.config import ModelSettings, validate_local_only_configuration
from app.llm.providers.base import ProviderError, Response, ToolCall


class OllamaProvider:
    """Local-only Ollama provider. Rejects non-loopback URLs and cloud model names."""

    name = "ollama"

    def __init__(
        self,
        settings: ModelSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        validate_local_only_configuration(settings)
        self.settings = settings
        self._transport = transport

    async def health(self) -> dict:
        try:
            async with httpx.AsyncClient(timeout=5, transport=self._transport) as client:
                response = await client.get(f"{self.settings.ollama_base_url}/api/tags")
                response.raise_for_status()
                return response.json()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama health check failed: {exc}") from exc

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> Response:
        payload: dict = {
            "model": self.settings.ollama_model,
            "messages": messages,
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": self.settings.temperature,
                "num_ctx": self.settings.num_ctx,
                "top_p": self.settings.top_p,
                "top_k": self.settings.top_k,
                "min_p": self.settings.min_p,
                "num_predict": self.settings.num_predict,
                "repeat_penalty": self.settings.repeat_penalty,
                "repeat_last_n": self.settings.repeat_last_n,
                "seed": self.settings.seed,
                "stop": self.settings.stop,
            },
        }
        if tools:
            payload["tools"] = tools

        try:
            async with httpx.AsyncClient(timeout=300, transport=self._transport) as client:
                response = await client.post(
                    f"{self.settings.ollama_base_url}/api/chat",
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama chat request failed: {exc}") from exc

        message = data.get("message", {})
        text = (message.get("content") or "").strip()
        raw_calls = message.get("tool_calls") or []

        tool_calls: list[ToolCall] = []
        for idx, call in enumerate(raw_calls):
            fn = call.get("function", {})
            name = fn.get("name", "")
            arguments = fn.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    decoded = json.loads(arguments)
                    arguments = decoded if isinstance(decoded, dict) else {}
                except json.JSONDecodeError:
                    arguments = {}
            call_id = str(call.get("id") or f"ollama_call_{idx}")
            tool_calls.append(ToolCall(id=call_id, name=name, arguments=arguments))

        return Response(text=text, tool_calls=tool_calls)
