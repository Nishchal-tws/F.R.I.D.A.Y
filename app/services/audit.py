"""Append-only audit log for tool calls.

One JSON object per line in the user data directory (outside the workspace, so
FRIDAY's own file tools cannot reach it). Entries record what was decided, never
secrets: arguments are redacted and tool output is stored as size + SHA-256 hash.

FRIDAY only ever appends. This is tamper-evident for honest mistakes and casual
inspection, not proof against someone with full access to the machine.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from app.core.paths import user_data_dir

logger = logging.getLogger(__name__)

_SENSITIVE_KEY_PARTS = ("api_key", "apikey", "token", "password", "passwd", "secret", "pin", "authorization")
_SECRET_VALUE_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|password|passwd|secret|pin)\s*[:=]\s*\S+"),
]
_MAX_STRING_CHARS = 300


def _default_audit_path() -> Path:
    override = os.getenv("FRIDAY_AUDIT_LOG_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return user_data_dir() / "audit.jsonl"


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_string(value: str) -> str:
    redacted = value
    for pattern in _SECRET_VALUE_PATTERNS:
        redacted = pattern.sub(lambda m: m.group(0).split("=")[0].split(":")[0] + "=***" if ("=" in m.group(0) or ":" in m.group(0)) else "***", redacted)
    if len(redacted) > _MAX_STRING_CHARS:
        digest = hashlib.sha256(redacted.encode("utf-8", errors="ignore")).hexdigest()
        redacted = redacted[:_MAX_STRING_CHARS] + f"...<truncated len={len(value)} sha256={digest}>"
    return redacted


def redact_arguments(tool: str, arguments: dict) -> dict:
    """Return a copy of tool arguments safe to write to the audit log."""
    redacted: dict = {}
    for key, value in (arguments or {}).items():
        if tool == "write_file" and key == "content" and isinstance(value, str):
            redacted[key] = {
                "_redacted": True,
                "bytes": len(value.encode("utf-8", errors="ignore")),
                "sha256": hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest(),
            }
        elif _is_sensitive_key(str(key)):
            redacted[key] = "***"
        elif isinstance(value, str):
            redacted[key] = _redact_string(value)
        elif isinstance(value, dict):
            redacted[key] = redact_arguments(tool, value)
        elif isinstance(value, list):
            redacted[key] = [
                _redact_string(item) if isinstance(item, str) else item for item in value
            ]
        else:
            redacted[key] = value
    return redacted


def summarize_output(output: str) -> dict:
    """Size/hash summary of a tool result, plus the shell exit code when present."""
    text = output or ""
    summary: dict = {
        "chars": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest(),
    }
    match = re.match(r"exit_code=(-?\d+)", text)
    if match:
        summary["exit_code"] = int(match.group(1))
    return summary


class AuditLog:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else _default_audit_path()

    def append(self, entry: dict) -> bool:
        """Append one entry. Returns False (and logs) when the write fails."""
        record = {"ts": datetime.now().isoformat(timespec="seconds"), **entry}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, default=str) + "\n")
            return True
        except OSError as exc:
            logger.error("Could not write audit log entry: %s", exc)
            return False

    def read_entries(self, limit: int | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        entries: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries[-limit:] if limit else entries
