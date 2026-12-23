from app.llm.providers.ollama_provider import OllamaProvider

# Backwards-compatible alias for existing imports and tests
OllamaClient = OllamaProvider

__all__ = ["OllamaClient", "OllamaProvider"]
