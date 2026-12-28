"""Cross-platform subprocess runner with process-tree cleanup.

Uses ``subprocess.Popen`` inside a worker thread rather than
``asyncio.create_subprocess_shell`` so commands work on Windows even when
uvicorn runs under ``SelectorEventLoop`` (for example, ``fastapi dev``).
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
from pathlib import Path
from typing import Mapping, Sequence


def kill_process_tree(process: subprocess.Popen) -> None:
    """Terminate a process and all of its descendants."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except Exception:
            try:
                process.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                process.kill()
            except OSError:
                pass
    try:
        process.wait(timeout=5)
    except Exception:
        pass


def _popen_kwargs(cwd: Path, env: Mapping[str, str] | None, shell: bool) -> dict:
    kwargs: dict = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": dict(env) if env is not None else None,
        "shell": shell,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return kwargs


async def run_command_async(
    command: str | Sequence[str],
    *,
    cwd: Path,
    timeout: int,
    env: Mapping[str, str] | None = None,
    shell: bool = True,
    max_output: int = 20_000,
) -> str:
    """Run a command asynchronously and kill its process tree on timeout or cancel."""
    process = subprocess.Popen(command, **_popen_kwargs(cwd, env, shell))
    try:
        stdout, stderr = await asyncio.wait_for(
            asyncio.to_thread(process.communicate),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        await asyncio.to_thread(kill_process_tree, process)
        return "exit_code=124\nCommand timed out."
    except asyncio.CancelledError:
        await asyncio.to_thread(kill_process_tree, process)
        raise

    output = (stdout + b"\n" + stderr).decode("utf-8", errors="replace").strip()
    if len(output) > max_output:
        output = output[-max_output:]
    return f"exit_code={process.returncode}\n{output}"


def run_command_sync(
    command: str | Sequence[str],
    *,
    cwd: Path,
    timeout: int,
    env: Mapping[str, str] | None = None,
    shell: bool = True,
    max_output: int = 20_000,
) -> str:
    """Run a command synchronously with process-tree cleanup on timeout."""
    process = subprocess.Popen(command, **_popen_kwargs(cwd, env, shell))
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(process)
        return "exit_code=124\nCommand timed out."

    output = (stdout + b"\n" + stderr).decode("utf-8", errors="replace").strip()
    if len(output) > max_output:
        output = output[-max_output:]
    return f"exit_code={process.returncode}\n{output}"
