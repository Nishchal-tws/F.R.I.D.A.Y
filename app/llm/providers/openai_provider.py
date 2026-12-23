from __future__ import annotations

import json

import httpx

from app.llm.providers.base import ModelKeyMissing, ProviderError, Response, ToolCall


def _to_openai_messages(messages: list[dict]) -> list[dict]:
    converted: list[dict] = []
    for msg in messages:
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            formatted_calls: list[dict] = []
            for idx, call in enumerate(msg["tool_calls"]):
                fn = call.get("function", {})
                args = fn.get("arguments") or {}
                if not isinstance(args, str):
                    args = json.dumps(args)
                formatted_calls.append(
                    {
                        "id": str(call.get("id") or f"openai_call_{idx}"),
                        "type": "function",
                        "function": {
                            "name": fn.get("name", ""),
                            "arguments": args,
                        },
                    }
                )
            entry: dict = {"role": "assistant", "tool_calls": formatted_calls}
            if msg.get("content"):
                entry["content"] = str(msg["content"])
            converted.append(entry)
            continue

        if role == "tool":
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": str(msg.get("tool_call_id") or ""),
                    "content": str(msg.get("content") or ""),
                }
            )
            continue

        converted.append({"role": role, "content": str(msg.get("content") or "")})
    return converted


class OpenAIProvider:
    """Opt-in cloud provider for OpenAI (and OpenAI-compatible) Chat Completions APIs."""

    name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        temperature: float | None = None,
        max_tokens: int | None = None,
        request_options: dict | None = None,
        timeout: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not api_key or not api_key.strip():
            raise ModelKeyMissing(f"API key is required for OpenAI model '{model}'.")
        self._api_key = api_key.strip()
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.request_options = dict(request_options or {})
        self.timeout = timeout
        self._transport = transport

    async def health(self) -> dict:
        return {
            "provider": self.name,
            "model": self.model,
            "key_set": bool(self._api_key),
        }

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> Response:
        payload: dict = {
            "model": self.model,
            "messages": _to_openai_messages(messages),
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            # Reasoning models reject the older max_tokens field on Chat Completions
            payload["max_completion_tokens"] = self.max_tokens
        if tools:
            payload["tools"] = tools
        payload.update(self.request_options)

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            raise ProviderError(
                f"OpenAI API error ({exc.response.status_code}): {exc.response.text}"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"OpenAI request failed: {exc}") from exc

        choices = data.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        text = (message.get("content") or "").strip()

        tool_calls: list[ToolCall] = []
        for idx, call in enumerate(message.get("tool_calls") or []):
            fn = call.get("function", {})
            raw_args = fn.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    decoded = json.loads(raw_args)
                    arguments = decoded if isinstance(decoded, dict) else {}
                except json.JSONDecodeError:
                    arguments = {}
            elif isinstance(raw_args, dict):
                arguments = raw_args
            else:
                arguments = {}

            tool_calls.append(
                ToolCall(
                    id=str(call.get("id") or f"openai_call_{idx}"),
                    name=str(fn.get("name", "")),
                    arguments=arguments,
                )
            )

        return Response(text=text, tool_calls=tool_calls)
