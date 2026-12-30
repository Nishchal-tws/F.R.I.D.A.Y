""" Safe file creation, patch editing, renaming, and deletion with unified diffs."""
from __future__ import annotations

import difflib
from pathlib import Path

from app.tools.registry import ToolContext, ToolError, _safe_path, is_secret_path


def _check_not_secret(path: str, target: Path, action: str) -> None:
    if is_secret_path(path) or is_secret_path(target):
        raise ToolError(f"Refusing to {action} secret file: {path}")


def _unified_diff(rel_path: str, before: str, after: str) -> str:
    diff = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )
    if len(diff) > 12_000:
        return diff[:12_000] + "\n... (diff truncated)"
    return diff or "(no changes)"


def create_file(ctx: ToolContext, path: str, content: str, overwrite: bool = False) -> str:
    """Create a new file inside the workspace (refuses to overwrite unless overwrite=True)."""
    target = _safe_path(ctx, path)
    _check_not_secret(path, target, "create")
    if target.exists() and not overwrite:
        raise ToolError(f"File already exists: {path} (use edit_file or pass overwrite=True)")
    before = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    rel = target.relative_to(ctx.workspace).as_posix()
    return f"Created {rel}\n{_unified_diff(rel, before, content)}"


def edit_file(
    ctx: ToolContext,
    path: str,
    old_text: str,
    new_text: str,
    replace_all: bool = False,
) -> str:
    """Apply an exact text replacement to an existing file and return a unified diff."""
    target = _safe_path(ctx, path)
    _check_not_secret(path, target, "edit")
    if not target.is_file():
        raise ToolError(f"File does not exist: {path}")
    if target.stat().st_size > ctx.max_file_bytes:
        raise ToolError("File exceeds configured size limit.")
    before = target.read_text(encoding="utf-8", errors="replace")
    if not old_text:
        raise ToolError("old_text must be non-empty.")
    count = before.count(old_text)
    if count == 0:
        raise ToolError(f"old_text not found in {path}.")
    if count > 1 and not replace_all:
        raise ToolError(
            f"old_text matched {count} times in {path}; provide more context or set replace_all=True."
        )
    after = before.replace(old_text, new_text) if replace_all else before.replace(old_text, new_text, 1)
    target.write_text(after, encoding="utf-8")
    rel = target.relative_to(ctx.workspace).as_posix()
    return f"Edited {rel}\n{_unified_diff(rel, before, after)}"


def rename_file(ctx: ToolContext, source: str, destination: str) -> str:
    """Rename or move a file inside the workspace."""
    src = _safe_path(ctx, source)
    dst = _safe_path(ctx, destination)
    _check_not_secret(source, src, "rename")
    _check_not_secret(destination, dst, "rename to")
    if not src.exists():
        raise ToolError(f"Source does not exist: {source}")
    if dst.exists():
        raise ToolError(f"Destination already exists: {destination}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return f"Renamed {src.relative_to(ctx.workspace).as_posix()} -> {dst.relative_to(ctx.workspace).as_posix()}"


def delete_file(ctx: ToolContext, path: str) -> str:
    """Delete a file inside the workspace (directories are refused)."""
    target = _safe_path(ctx, path)
    _check_not_secret(path, target, "delete")
    if not target.exists():
        raise ToolError(f"File does not exist: {path}")
    if target.is_dir():
        raise ToolError(f"Refusing to delete a directory: {path}")
    rel = target.relative_to(ctx.workspace).as_posix()
    target.unlink()
    return f"Deleted {rel}"


def preview_file_change(ctx: ToolContext, tool: str, arguments: dict) -> str | None:
    """Compute a unified diff preview BEFORE a file-mutating tool executes."""
    try:
        if tool in ("write_file", "create_file"):
            path = str(arguments.get("path", ""))
            content = str(arguments.get("content", ""))
            target = _safe_path(ctx, path)
            _check_not_secret(path, target, "preview")
            before = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
            return _unified_diff(target.relative_to(ctx.workspace).as_posix(), before, content)
        if tool == "edit_file":
            path = str(arguments.get("path", ""))
            old_text = str(arguments.get("old_text", ""))
            new_text = str(arguments.get("new_text", ""))
            replace_all = bool(arguments.get("replace_all", False))
            target = _safe_path(ctx, path)
            _check_not_secret(path, target, "preview")
            if not target.is_file() or not old_text:
                return None
            before = target.read_text(encoding="utf-8", errors="replace")
            if old_text not in before:
                return None
            after = before.replace(old_text, new_text) if replace_all else before.replace(old_text, new_text, 1)
            return _unified_diff(target.relative_to(ctx.workspace).as_posix(), before, after)
        if tool == "rename_file":
            src = str(arguments.get("source", ""))
            dst = str(arguments.get("destination", ""))
            return f"rename {src} -> {dst}"
        if tool == "delete_file":
            path = str(arguments.get("path", ""))
            target = _safe_path(ctx, path)
            _check_not_secret(path, target, "preview")
            if not target.is_file():
                return None
            before = target.read_text(encoding="utf-8", errors="replace")
            return _unified_diff(target.relative_to(ctx.workspace).as_posix(), before, "")
    except Exception:
        return None
    return None
