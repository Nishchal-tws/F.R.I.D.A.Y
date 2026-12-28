"""Broader Git operations (read R0, local commit/branch R1, remote/history R2)."""
from __future__ import annotations

import subprocess

from app.tools.registry import (
    ToolContext,
    ToolError,
    _filter_secret_diff,
    _safe_path,
    is_secret_path,
    shell_environment,
)


def _run_git(ctx: ToolContext, args: list[str], *, redact_secrets: bool = False) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=ctx.workspace,
        capture_output=True,
        text=True,
        timeout=ctx.shell_timeout_seconds,
        env=shell_environment(),
    )
    out = r.stdout
    if redact_secrets:
        out = _filter_secret_diff(out)
    combined = (out + ("\n" + r.stderr if r.stderr else "")).strip()
    if len(combined) > 20_000:
        combined = combined[-20_000:]
    if r.returncode != 0:
        return f"exit_code={r.returncode}\n{combined}"
    return combined or "(ok)"


# --- R0: Read-only Git inspection ---

def git_log(ctx: ToolContext, limit: int = 15) -> str:
    limit = max(1, min(int(limit), 100))
    return _run_git(ctx, ["log", f"-n{limit}", "--oneline", "--decorate"])


def git_show(ctx: ToolContext, ref: str = "HEAD") -> str:
    return _run_git(ctx, ["show", "--stat", "--patch", ref], redact_secrets=True)


def git_branches(ctx: ToolContext) -> str:
    return _run_git(ctx, ["branch", "-a", "-vv"])


def git_blame(ctx: ToolContext, path: str, start_line: int = 1, end_line: int = 80) -> str:
    target = _safe_path(ctx, path)
    if is_secret_path(path) or is_secret_path(target):
        raise ToolError(f"Refusing to blame secret file: {path}")
    if not target.is_file():
        raise ToolError(f"File does not exist: {path}")
    start_line = max(1, int(start_line))
    end_line = max(start_line, min(int(end_line), start_line + 200))
    rel = target.relative_to(ctx.workspace).as_posix()
    return _run_git(ctx, ["blame", f"-L{start_line},{end_line}", "--", rel])


# --- R1: Local workspace / branch mutations ---

def git_stage(ctx: ToolContext, paths: str = ".") -> str:
    items = [p.strip() for p in paths.split() if p.strip()] or ["."]
    for p in items:
        if p != "." and is_secret_path(p):
            raise ToolError(f"Refusing to stage secret file: {p}")
    return _run_git(ctx, ["add", "--", *items])


def git_commit(ctx: ToolContext, message: str) -> str:
    msg = message.strip()
    if not msg:
        raise ToolError("Commit message must not be empty.")
    return _run_git(ctx, ["commit", "-m", msg])


def git_checkout(ctx: ToolContext, branch: str, create: bool = False) -> str:
    name = branch.strip()
    if not name:
        raise ToolError("Branch name must not be empty.")
    args = ["checkout", "-b", name] if create else ["checkout", name]
    return _run_git(ctx, args)


# --- R2: Remote & history-rewriting operations ---

def git_push(ctx: ToolContext, remote: str = "origin", branch: str = "", force: bool = False) -> str:
    args = ["push"]
    if force:
        args.append("--force-with-lease")
    args.append(remote.strip() or "origin")
    if branch.strip():
        args.append(branch.strip())
    return _run_git(ctx, args)


def git_pull(ctx: ToolContext, remote: str = "origin", branch: str = "") -> str:
    args = ["pull", remote.strip() or "origin"]
    if branch.strip():
        args.append(branch.strip())
    return _run_git(ctx, args)


def git_merge(ctx: ToolContext, branch: str) -> str:
    name = branch.strip()
    if not name:
        raise ToolError("Branch name must not be empty.")
    return _run_git(ctx, ["merge", name])


def git_rebase(ctx: ToolContext, onto: str) -> str:
    target = onto.strip()
    if not target:
        raise ToolError("Rebase target must not be empty.")
    return _run_git(ctx, ["rebase", target])


def git_reset(ctx: ToolContext, mode: str = "mixed", ref: str = "HEAD") -> str:
    chosen_mode = mode.strip().lower()
    if chosen_mode not in {"soft", "mixed", "hard"}:
        raise ToolError("git_reset mode must be one of: soft, mixed, hard.")
    return _run_git(ctx, ["reset", f"--{chosen_mode}", ref.strip() or "HEAD"])
