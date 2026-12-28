"""Incremental repository indexing and keyword/symbol retrieval."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from app.core.paths import user_data_dir
from app.tools.registry import ToolContext
from app.tools.repo import iter_workspace_files

_SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE),
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
    re.compile(r"^\s*(?:export\s+)?(?:interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE),
    re.compile(r"^\s*(?:pub\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE),
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE),
]
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def _index_file_path(workspace: Path) -> Path:
    digest = hashlib.sha256(str(workspace.resolve()).encode("utf-8")).hexdigest()[:16]
    folder = user_data_dir() / "indexes"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{digest}.json"


def _extract_symbols(text: str) -> list[str]:
    seen: list[str] = []
    seen_set: set[str] = set()
    for pat in _SYMBOL_PATTERNS:
        for match in pat.finditer(text):
            name = match.group(1)
            if name not in seen_set:
                seen_set.add(name)
                seen.append(name)
                if len(seen) >= 100:
                    return seen
    return seen


def _extract_tokens(text: str) -> list[str]:
    counts: dict[str, int] = {}
    for tok in _TOKEN_RE.findall(text.lower()):
        counts[tok] = counts.get(tok, 0) + 1
    # Keep the top 150 distinct tokens per file to keep the index compact.
    return [tok for tok, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:150]]


def _update_index(ctx: ToolContext) -> dict:
    index_path = _index_file_path(ctx.workspace)
    existing: dict[str, dict] = {}
    if index_path.is_file():
        try:
            existing = json.loads(index_path.read_text(encoding="utf-8")).get("files", {})
        except (OSError, json.JSONDecodeError):
            existing = {}

    updated: dict[str, dict] = {}
    reindexed = 0
    for path, rel in iter_workspace_files(ctx.workspace):
        rel_str = rel.as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_size > ctx.max_file_bytes:
            continue
        prev = existing.get(rel_str)
        if prev and prev.get("mtime_ns") == stat.st_mtime_ns and prev.get("size") == stat.st_size:
            updated[rel_str] = prev
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        updated[rel_str] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "symbols": _extract_symbols(text),
            "tokens": _extract_tokens(text),
        }
        reindexed += 1

    payload = {"workspace": str(ctx.workspace.resolve()), "files": updated}
    index_path.write_text(json.dumps(payload), encoding="utf-8")
    return {
        "indexed_files": len(updated),
        "reindexed_files": reindexed,
        "index_path": str(index_path),
        "files": updated,
    }


def index_workspace(ctx: ToolContext) -> str:
    """Build or incrementally refresh the workspace symbol & keyword index."""
    result = _update_index(ctx)
    return json.dumps(
        {
            "indexed_files": result["indexed_files"],
            "reindexed_files": result["reindexed_files"],
        },
        indent=2,
    )


def search_index(ctx: ToolContext, query: str, top_k: int = 10) -> str:
    """Retrieve the most relevant workspace files and symbols for a query."""
    terms = [t.lower() for t in _TOKEN_RE.findall(query)] or [query.strip().lower()]
    terms = [t for t in terms if t]
    if not terms:
        return "(empty query)"

    files = _update_index(ctx)["files"]
    scored: list[tuple[int, str, list[str]]] = []
    for rel_str, entry in files.items():
        score = 0
        rel_lower = rel_str.lower()
        symbols: list[str] = entry.get("symbols", [])
        tokens: set[str] = set(entry.get("tokens", []))
        matched_symbols: list[str] = []

        for term in terms:
            if term in rel_lower:
                score += 6
            for sym in symbols:
                if term in sym.lower():
                    score += 5
                    if sym not in matched_symbols:
                        matched_symbols.append(sym)
            if term in tokens:
                score += 2
        if score > 0:
            scored.append((score, rel_str, matched_symbols[:10]))

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_k = max(1, min(int(top_k), 30))
    results = [
        {"path": rel_str, "score": score, "matched_symbols": syms}
        for score, rel_str, syms in scored[:top_k]
    ]
    return json.dumps({"query": query, "results": results}, indent=2)
