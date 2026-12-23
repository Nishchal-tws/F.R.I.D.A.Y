from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path
from typing import Protocol

# Provider name -> environment variable / .env key holding its API key.
DEFAULT_ENV_VARS: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
}


class KeyStore(Protocol):
    """Interface for storing per-provider API keys. Keys are never logged or returned in bulk."""

    def has_key(self, provider: str) -> bool: ...

    def get_key(self, provider: str) -> str | None: ...

    def set_key(self, provider: str, key: str) -> None: ...

    def delete_key(self, provider: str) -> bool: ...


def _normalize_provider(provider: str) -> str:
    normalized = provider.strip().lower()
    if not normalized:
        raise ValueError("Provider name must not be empty.")
    return normalized


def _validate_key(key: str) -> str:
    cleaned = key.strip()
    if not cleaned:
        raise ValueError("API key must not be empty.")
    return cleaned


class InMemoryKeyStore:
    """Plain dict-backed store. Useful for tests and as a shape for a future keyring backend."""

    def __init__(self, initial: dict[str, str] | None = None):
        self._keys: dict[str, str] = {}
        for provider, key in (initial or {}).items():
            self.set_key(provider, key)

    def has_key(self, provider: str) -> bool:
        return self.get_key(provider) is not None

    def get_key(self, provider: str) -> str | None:
        value = self._keys.get(_normalize_provider(provider))
        return value if value else None

    def set_key(self, provider: str, key: str) -> None:
        self._keys[_normalize_provider(provider)] = _validate_key(key)

    def delete_key(self, provider: str) -> bool:
        return self._keys.pop(_normalize_provider(provider), None) is not None


class EnvKeyStore:
    """Reads provider keys from environment variables; set/delete also update the .env file.

    The live ``environ`` mapping is updated immediately, so a key saved at runtime is
    usable without a restart. Pass a plain ``dict`` and a temp file in tests so the real
    environment and .env are never touched. Pass ``env_file=None`` for memory-only use.
    """

    def __init__(
        self,
        env_file: Path | str | None = ".env",
        environ: MutableMapping[str, str] | None = None,
        env_vars: dict[str, str] | None = None,
    ):
        self.env_file = Path(env_file) if env_file is not None else None
        self._environ: MutableMapping[str, str] = os.environ if environ is None else environ
        self._env_vars = {
            _normalize_provider(name): var for name, var in DEFAULT_ENV_VARS.items()
        }
        for name, var in (env_vars or {}).items():
            self._env_vars[_normalize_provider(name)] = var

    def _var_name(self, provider: str) -> str:
        normalized = _normalize_provider(provider)
        if normalized in self._env_vars:
            return self._env_vars[normalized]
        # Future providers follow the same convention: <PROVIDER>_API_KEY
        return f"{normalized.upper()}_API_KEY"

    def has_key(self, provider: str) -> bool:
        return self.get_key(provider) is not None

    def get_key(self, provider: str) -> str | None:
        value = self._environ.get(self._var_name(provider))
        if value is None:
            return None
        value = value.strip()
        return value or None

    def set_key(self, provider: str, key: str) -> None:
        var_name = self._var_name(provider)
        cleaned = _validate_key(key)
        self._environ[var_name] = cleaned
        if self.env_file is not None:
            self._set_in_env_file(var_name, cleaned)

    def delete_key(self, provider: str) -> bool:
        var_name = self._var_name(provider)
        existed = self.get_key(provider) is not None
        self._environ.pop(var_name, None)
        if self.env_file is not None:
            self._remove_from_env_file(var_name)
        return existed

    # -- .env file handling (preserves unrelated lines and comments verbatim) --

    @staticmethod
    def _line_var(line: str) -> str | None:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            return None
        return stripped.split("=", 1)[0].strip()

    def _read_lines(self) -> list[str]:
        if self.env_file is None or not self.env_file.exists():
            return []
        return self.env_file.read_text(encoding="utf-8").splitlines()

    def _write_lines(self, lines: list[str]) -> None:
        assert self.env_file is not None
        self.env_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.env_file.with_name(self.env_file.name + ".tmp")
        tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp_path.replace(self.env_file)

    def _set_in_env_file(self, var_name: str, value: str) -> None:
        lines = self._read_lines()
        new_lines: list[str] = []
        replaced = False
        for line in lines:
            if self._line_var(line) == var_name:
                if not replaced:
                    new_lines.append(f"{var_name}={value}")
                    replaced = True
                # drop any duplicate definitions of the same variable
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(f"{var_name}={value}")
        self._write_lines(new_lines)

    def _remove_from_env_file(self, var_name: str) -> None:
        lines = self._read_lines()
        kept = [line for line in lines if self._line_var(line) != var_name]
        if len(kept) != len(lines):
            self._write_lines(kept)
