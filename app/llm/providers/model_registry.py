from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ModelEntry:
    id: str
    label: str
    provider: str
    model_name: str
    requires_key: bool
    is_local: bool
    deprecated: bool = False
    # Extra request fields this model needs from its provider, e.g. reasoning_effort
    request_options: dict = field(default_factory=dict, hash=False, compare=False)


def _claude(model_name: str, label: str, *, deprecated: bool = False) -> ModelEntry:
    return ModelEntry(
        id=model_name,
        label=label,
        provider="anthropic",
        model_name=model_name,
        requires_key=True,
        is_local=False,
        deprecated=deprecated,
    )


def _openai(
    model_name: str,
    label: str,
    *,
    deprecated: bool = False,
    request_options: dict | None = None,
) -> ModelEntry:
    return ModelEntry(
        id=model_name,
        label=label,
        provider="openai",
        model_name=model_name,
        requires_key=True,
        is_local=False,
        deprecated=deprecated,
        request_options=request_options or {},
    )


LOCAL_MODELS: tuple[ModelEntry, ...] = (
    ModelEntry(
        id="local-qwen",
        label="Local (Ollama)",
        provider="ollama",
        model_name="qwen2.5:7b-instruct",
        requires_key=False,
        is_local=True,
    ),
)

# Models the Claude API still serves. Retired models are left out because requests to them fail.
ANTHROPIC_MODELS: tuple[ModelEntry, ...] = (
    _claude("claude-fable-5-2", "Claude Fable 5.2"),
    _claude("claude-fable-5-1", "Claude Fable 5.1"),
    _claude("claude-fable-5", "Claude Fable 5"),
    _claude("claude-mythos-5-2", "Claude Mythos 5.2"),
    _claude("claude-mythos-5-1", "Claude Mythos 5.1"),
    _claude("claude-mythos-5", "Claude Mythos 5"),
    _claude("claude-mythos-preview", "Claude Mythos Preview", deprecated=True),
    _claude("claude-opus-5-6", "Claude Opus 5.6"),
    _claude("claude-opus-5-5", "Claude Opus 5.5"),
    _claude("claude-opus-5", "Claude Opus 5"),
    _claude("claude-opus-4-8", "Claude Opus 4.8"),
    _claude("claude-opus-4-7", "Claude Opus 4.7"),
    _claude("claude-opus-4-6", "Claude Opus 4.6"),
    _claude("claude-opus-4-5-20251101", "Claude Opus 4.5", deprecated=True),
    _claude("claude-sonnet-5-6", "Claude Sonnet 5.6"),
    _claude("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    _claude("claude-sonnet-5", "Claude Sonnet 5"),
    _claude("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    _claude("claude-haiku-5-5", "Claude Haiku 5.5"),
    _claude("claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
)

# Text models that support function calling on Chat Completions. Pro models are left out:
# they are served through the Responses API, which OpenAIProvider does not speak.
OPENAI_MODELS: tuple[ModelEntry, ...] = (
    _openai("gpt-6.3-astra", "GPT-6.3 Astra"),
    _openai("gpt-6.2-astra", "GPT-6.2 Astra"),
    _openai("gpt-6-astra", "GPT-6 Astra"),
    _openai("gpt-6.2-sol", "GPT-6.2 Sol"),
    _openai("gpt-6.1-sol", "GPT-6.1 Sol"),
    _openai("gpt-6-sol", "GPT-6 Sol"),
    _openai("gpt-6.1-terra", "GPT-6.1 Terra"),
    # Chat Completions only allows function calling on this model with reasoning_effort "none"
    _openai("gpt-6-luna", "GPT-6 Luna", request_options={"reasoning_effort": "none"}),
    _openai("gpt-5.6-sol", "GPT-5.6 Sol"),
    _openai("gpt-5.6-terra", "GPT-5.6 Terra"),
    _openai("gpt-5.6-luna", "GPT-5.6 Luna"),
    _openai("gpt-5.5", "GPT-5.5"),
    _openai("gpt-5.4", "GPT-5.4"),
    _openai("gpt-5.4-mini", "GPT-5.4 mini"),
    _openai("gpt-5.4-nano", "GPT-5.4 nano", deprecated=True),
    _openai("gpt-5.2", "GPT-5.2"),
    _openai("gpt-5.1", "GPT-5.1", deprecated=True),
    _openai("gpt-4.1", "GPT-4.1", deprecated=True),
    _openai("gpt-4.1-mini", "GPT-4.1 mini", deprecated=True),
    _openai("gpt-4o", "GPT-4o", deprecated=True),
    _openai("gpt-4o-mini", "GPT-4o mini", deprecated=True),
)

DEFAULT_MODELS: tuple[ModelEntry, ...] = LOCAL_MODELS + ANTHROPIC_MODELS + OPENAI_MODELS


class ModelRegistry:
    """In-memory catalog of configured models and which one is currently active."""

    def __init__(self, models: list[ModelEntry] | tuple[ModelEntry, ...], default_id: str):
        if not models:
            raise ValueError("ModelRegistry requires at least one model entry.")
        self._models: dict[str, ModelEntry] = {}
        for entry in models:
            if entry.id in self._models:
                raise ValueError(f"Duplicate model id in registry: '{entry.id}'")
            self._models[entry.id] = entry
        if default_id not in self._models:
            raise KeyError(f"Default model '{default_id}' not found in registry.")
        self._active_id = default_id

    @classmethod
    def default(cls) -> ModelRegistry:
        return cls(DEFAULT_MODELS, default_id="local-qwen")

    @classmethod
    def from_json(cls, path: Path | str) -> ModelRegistry:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        entries = [
            ModelEntry(
                id=item["id"],
                label=item["label"],
                provider=item["provider"],
                model_name=item["model"],
                requires_key=bool(item.get("requires_key", item["provider"] != "ollama")),
                is_local=bool(item.get("is_local", item["provider"] == "ollama")),
                deprecated=bool(item.get("deprecated", False)),
                request_options=dict(item.get("request_options", {})),
            )
            for item in data["models"]
        ]
        return cls(entries, default_id=data["default"])

    def list_models(self, provider: str | None = None, include_deprecated: bool = True) -> list[ModelEntry]:
        return [
            entry
            for entry in self._models.values()
            if (provider is None or entry.provider == provider)
            and (include_deprecated or not entry.deprecated)
        ]

    def get(self, model_id: str) -> ModelEntry:
        if model_id not in self._models:
            raise KeyError(f"Unknown model id: '{model_id}'")
        return self._models[model_id]

    def active(self) -> ModelEntry:
        return self._models[self._active_id]

    def set_active(self, model_id: str) -> ModelEntry:
        entry = self.get(model_id)
        self._active_id = entry.id
        return entry
