from __future__ import annotations

import httpx

from app.core.config import ModelSettings
from app.llm.keys.store import KeyStore
from app.llm.providers.anthropic_provider import AnthropicProvider
from app.llm.providers.base import LLMProvider, ModelKeyMissing, ProviderError
from app.llm.providers.model_registry import ModelEntry, ModelRegistry
from app.llm.providers.ollama_provider import OllamaProvider
from app.llm.providers.openai_provider import OpenAIProvider


class ModelSelector:
    """Turns the registry's active model into a ready-to-use provider.

    Safety rules, matching the README privacy model:

    - A cloud model without an API key raises :class:`ModelKeyMissing` — it never
      silently falls back to another model, so a session cannot quietly switch
      from local to cloud or between cloud providers.
    - ``set_active()`` validates the key *before* switching, so the active model
      is left unchanged when the key is missing.
    """

    def __init__(
        self,
        registry: ModelRegistry,
        key_store: KeyStore,
        settings: ModelSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.registry = registry
        self.key_store = key_store
        self.settings = settings
        self._transport = transport

    def active(self) -> ModelEntry:
        return self.registry.active()

    def has_key_for(self, model_id: str) -> bool:
        entry = self.registry.get(model_id)
        return not entry.requires_key or self.key_store.has_key(entry.provider)

    def set_active(self, model_id: str) -> ModelEntry:
        entry = self.registry.get(model_id)
        if entry.requires_key and not self.key_store.has_key(entry.provider):
            raise self._missing_key_error(entry)
        return self.registry.set_active(entry.id)

    def resolve(self, model_id: str | None = None) -> LLMProvider:
        entry = self.registry.get(model_id) if model_id is not None else self.registry.active()
        return self._build(entry)

    # -- internals --

    @staticmethod
    def _missing_key_error(entry: ModelEntry) -> ModelKeyMissing:
        return ModelKeyMissing(
            f'Set an API key for "{entry.label}" to use it, or switch to the local model.',
            model_label=entry.label,
            model_id=entry.id,
            provider=entry.provider,
        )

    def _require_key(self, entry: ModelEntry) -> str:
        key = self.key_store.get_key(entry.provider)
        if not key:
            raise self._missing_key_error(entry)
        return key

    def _build(self, entry: ModelEntry) -> LLMProvider:
        provider_name = entry.provider.strip().lower()
        if provider_name == "ollama":
            return self._build_ollama(entry)
        if provider_name == "anthropic":
            return AnthropicProvider(
                self._require_key(entry),
                entry.model_name,
                transport=self._transport,
            )
        if provider_name == "openai":
            return OpenAIProvider(
                self._require_key(entry),
                entry.model_name,
                request_options=dict(entry.request_options),
                transport=self._transport,
            )
        raise ProviderError(
            f"No provider adapter registered for '{entry.provider}' (model '{entry.id}')."
        )

    def _build_ollama(self, entry: ModelEntry) -> OllamaProvider:
        settings = self.settings
        if settings is None:
            from app.core.config import model_settings

            settings = model_settings
        # Keep the configured ollama_model for the default local entry; override for named local entries
        if entry.id != "local-qwen" and settings.ollama_model != entry.model_name:
            settings = settings.model_copy(update={"ollama_model": entry.model_name})
        return OllamaProvider(settings, transport=self._transport)
