""" Developer command detection, test/lint/build runners, and dev process inspection."""
from __future__ import annotations

import csv
import io
import json
import os
import subprocess
from pathlib import Path

from app.tools.process_runner import run_command_sync
from app.tools.registry import ToolContext, ToolError, shell_environment

_DEV_PROCESS_KEYWORDS = (
    "python",
    "uvicorn",
    "pytest",
    "node",
    "npm",
    "pnpm",
    "yarn",
    "bun",
    "vite",
    "next",
    "go",
    "cargo",
    "rustc",
    "java",
    "dotnet",
    "ollama",
)


def _detect_commands_dict(workspace: Path) -> dict[str, str | None]:
    test_cmd: str | None = None
    lint_cmd: str | None = None
    build_cmd: str | None = None

    pkg_json = workspace / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore"))
            scripts = data.get("scripts") or {}
            runner = "npm run"
            if (workspace / "pnpm-lock.yaml").is_file():
                runner = "pnpm"
            elif (workspace / "yarn.lock").is_file():
                runner = "yarn"
            elif (workspace / "bun.lockb").is_file() or (workspace / "bun.lock").is_file():
                runner = "bun run"
            if "test" in scripts:
                test_cmd = f"{runner} test"
            if "lint" in scripts:
                lint_cmd = f"{runner} lint"
            if "build" in scripts:
                build_cmd = f"{runner} build"
        except json.JSONDecodeError:
            pass

    if (workspace / "pyproject.toml").is_file() or (workspace / "pytest.ini").is_file() or (workspace / "tests").is_dir():
        test_cmd = test_cmd or "python -m pytest -q"
        pyproject_text = ""
        if (workspace / "pyproject.toml").is_file():
            pyproject_text = (workspace / "pyproject.toml").read_text(encoding="utf-8", errors="ignore").lower()
        if not lint_cmd and "ruff" in pyproject_text:
            lint_cmd = "ruff check ."
        elif not lint_cmd and "flake8" in pyproject_text:
            lint_cmd = "flake8 ."

    if (workspace / "Cargo.toml").is_file():
        test_cmd = test_cmd or "cargo test"
        lint_cmd = lint_cmd or "cargo clippy"
        build_cmd = build_cmd or "cargo build"

    if (workspace / "go.mod").is_file():
        test_cmd = test_cmd or "go test ./..."
        lint_cmd = lint_cmd or "go vet ./..."
        build_cmd = build_cmd or "go build ./..."

    return {"test": test_cmd, "lint": lint_cmd, "build": build_cmd}


def detect_dev_commands(ctx: ToolContext) -> str:
    """Detect standard test, lint, and build commands for this workspace."""
    return json.dumps(_detect_commands_dict(ctx.workspace), indent=2)


def resolve_dev_command(ctx: ToolContext, kind: str, command: str = "") -> str:
    chosen = command.strip() or (_detect_commands_dict(ctx.workspace).get(kind) or "")
    if not chosen:
        raise ToolError(f"No {kind} command detected for this workspace; pass an explicit command.")
    return chosen


def _run_dev_kind(ctx: ToolContext, kind: str, command: str = "") -> str:
    chosen = resolve_dev_command(ctx, kind, command)
    return run_command_sync(
        chosen,
        cwd=ctx.workspace,
        timeout=ctx.shell_timeout_seconds,
        env=shell_environment(),
        shell=True,
    )


def run_tests(ctx: ToolContext, command: str = "") -> str:
    """Run the workspace test suite (auto-detected if command is omitted)."""
    return _run_dev_kind(ctx, "test", command)


def run_lint(ctx: ToolContext, command: str = "") -> str:
    """Run the workspace linter (auto-detected if command is omitted)."""
    return _run_dev_kind(ctx, "lint", command)


def run_build(ctx: ToolContext, command: str = "") -> str:
    """Run the workspace build (auto-detected if command is omitted)."""
    return _run_dev_kind(ctx, "build", command)


def list_dev_processes(ctx: ToolContext) -> str:
    """List running developer-related processes (python, node, uvicorn, pytest, etc.)."""
    rows: list[dict[str, str | int]] = []
    if os.name == "nt":
        r = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        for line in csv.reader(io.StringIO(r.stdout)):
            if len(line) < 2:
                continue
            name, pid_str = line[0], line[1]
            if any(k in name.lower() for k in _DEV_PROCESS_KEYWORDS):
                try:
                    pid = int(pid_str)
                except ValueError:
                    pid = 0
                rows.append({"name": name, "pid": pid})
    else:
        r = subprocess.run(
            ["ps", "-eo", "pid,comm"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        for line in r.stdout.splitlines()[1:]:
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            pid_str, name = parts
            if any(k in name.lower() for k in _DEV_PROCESS_KEYWORDS):
                try:
                    pid = int(pid_str)
                except ValueError:
                    pid = 0
                rows.append({"name": name, "pid": pid})
    return json.dumps({"processes": rows[:100]}, indent=2)
