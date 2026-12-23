from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCall:
    id: str  # Anthropic and OpenAI both need this id to match tool results
    name: str
    arguments: dict


@dataclass
class Response:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)


class ModelKeyMissing(RuntimeError):
    """Raised when a selected cloud model has no API key configured."""

    code = "model_key_missing"

    def __init__(
        self,
        message: str = "",
        *,
        model_label: str | None = None,
        model_id: str | None = None,
        provider: str | None = None,
    ):
        super().__init__(message)
        self.model_label = model_label
        self.model_id = model_id
        self.provider = provider


class ProviderError(RuntimeError):
    """Raised when an LLM provider request fails."""


class LLMProvider(Protocol):
    name: str

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> Response: ...

    async def health(self) -> dict: ...


# Backwards-compatible alias
llmProvider = LLMProvider
