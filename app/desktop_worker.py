"""Windows-session worker for FRIDAY's typed PC tools.

Run with ``python -m app.desktop_worker`` after the FastAPI server is up.
The worker exposes typed, bounded capabilities registered with the local server.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import csv
import io
import json
import os
import re
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlparse

from websockets.asyncio.client import connect

from app.services.devices import PC_TOOL_NAMES, device_auth_token

_app_catalog_cache: tuple[float, list[dict[str, str]]] | None = None
MAX_WORKER_JOBS = 4

def list_processes() -> str:
    result = subprocess.run(
        ["tasklist.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "tasklist failed")
    rows = []
    for row in csv.reader(io.StringIO(result.stdout)):
        if len(row) >= 2:
            rows.append({"image": row[0], "pid": row[1]})
        if len(rows) >= 150:
            break
    return json.dumps(rows)


def list_windows() -> str:
    command = (
        "Get-Process | Where-Object { $_.MainWindowHandle -ne 0 } | "
        "Select-Object ProcessName,Id,MainWindowTitle | ConvertTo-Json -Compress"
    )
    powershell = os.environ.get("WINDIR", r"C:\Windows") + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "window enumeration failed")
    text = result.stdout.strip()
    if not text:
        return "[]"
    try:
        value: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError("PowerShell returned invalid window data") from exc
    if isinstance(value, dict):
        value = [value]
    return json.dumps(value[:100])


def list_apps() -> str:
    """List apps registered in the current user's Windows AppsFolder catalog."""
    global _app_catalog_cache
    now = time.monotonic()
    if _app_catalog_cache is not None and now - _app_catalog_cache[0] < 120:
        return json.dumps(_app_catalog_cache[1], ensure_ascii=False)
    command = (
        "Get-StartApps | Where-Object { $_.Name -and $_.AppID } | "
        "Sort-Object Name,AppID -Unique | Select-Object -First 500 Name,AppID | "
        "ConvertTo-Json -Compress"
    )
    powershell = os.environ.get("WINDIR", r"C:\Windows") + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Windows app discovery failed")
    output = result.stdout.strip()
    if not output:
        return "[]"
    try:
        entries: Any = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError("PowerShell returned invalid app catalog data") from exc
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise RuntimeError("Windows app catalog had an unexpected format")
    apps = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name", "")).strip()
        app_id = str(item.get("AppID", "")).strip()
        if name and app_id:
            apps.append({"name": name, "app_id": app_id})
    _app_catalog_cache = (time.monotonic(), apps[:500])
    return json.dumps(_app_catalog_cache[1], ensure_ascii=False)


def open_app(app_id: str) -> str:
    app_id = app_id.strip()
    if not app_id or len(app_id) > 512:
        raise ValueError("Select an app_id returned by pc_list_apps.")
    apps = json.loads(list_apps())
    selected = next((item for item in apps if item["app_id"] == app_id), None)
    if selected is None:
        raise ValueError("That app is not in the current Windows app catalog. Run pc_list_apps first.")
    status = ctypes.windll.shell32.ShellExecuteW(
        None, "open", f"shell:AppsFolder\\{app_id}", None, None, 1
    )
    if status <= 32:
        raise OSError(f"Windows could not launch '{selected['name']}' (ShellExecute status {status}).")
    return json.dumps({"app_id": app_id, "name": selected["name"], "started": True}, ensure_ascii=False)


def execute_tool(name: str, arguments: dict[str, Any]) -> str:
    if name == "pc_list_processes":
        return list_processes()
    if name == "pc_list_windows":
        return list_windows()
    if name == "pc_list_apps":
        return list_apps()
    if name == "pc_open_app":
        return open_app(str(arguments.get("app_id", "")))
    raise ValueError(f"Unsupported worker tool: {name}")


async def _serve(url: str, device_id: str) -> None:
    async with connect(url, max_size=1_000_000, ping_interval=20, ping_timeout=20) as websocket:
        await websocket.send(json.dumps({"type": "authenticate", "token": device_auth_token()}))
        first = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        if first.get("type") != "authenticated":
            raise RuntimeError(first.get("detail", "Server rejected PC worker authentication."))

        await websocket.send(json.dumps({
            "type": "register",
            "device_id": device_id,
            "device_type": "windows_pc",
            "capabilities": sorted(PC_TOOL_NAMES),
        }))
        registered = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        if registered.get("type") != "registered":
            raise RuntimeError(registered.get("detail", "Server rejected PC worker registration."))
        print(f"FRIDAY PC worker connected as {device_id}; press Ctrl+C to stop.")
        jobs: dict[str, asyncio.Task] = {}
        send_lock = asyncio.Lock()

        async def execute_request(message: dict[str, Any]) -> None:
            request_id = str(message.get("request_id", ""))
            try:
                name = str(message.get("tool", ""))
                arguments = message.get("arguments", {})
                if name not in PC_TOOL_NAMES or not isinstance(arguments, dict):
                    raise ValueError("Invalid PC action request.")
                if name == "pc_open_app" and not isinstance(arguments.get("app_id"), str):
                    raise ValueError("pc_open_app requires a string app_id.")
                if name == "pc_open_app":
                    # Pre-warm the catalog off the event loop so a stale cache
                    # never stalls pings or cancel messages, then launch synchronously
                    # at the last possible moment so cancellation stops the launch.
                    await asyncio.to_thread(list_apps)
                    output = execute_tool(name, arguments)
                else:
                    output = await asyncio.to_thread(execute_tool, name, arguments)
                response = {"type": "result", "request_id": request_id, "output": output}
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                response = {"type": "result", "request_id": request_id, "error": str(exc)[:1000]}
            async with send_lock:
                await websocket.send(json.dumps(response))

        try:
            async for raw in websocket:
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                request_id = str(message.get("request_id", ""))
                if message.get("type") == "cancel":
                    task = jobs.get(request_id)
                    if task is not None and not task.done():
                        task.cancel()
                    continue
                if (
                    message.get("type") != "execute"
                    or not re.fullmatch(r"[0-9a-f]{32}", request_id)
                    or request_id in jobs
                ):
                    continue
                if len(jobs) >= MAX_WORKER_JOBS:
                    async with send_lock:
                        await websocket.send(json.dumps({
                            "type": "result",
                            "request_id": request_id,
                            "error": "PC worker is busy. Retry after the current actions finish.",
                        }))
                    continue
                task = asyncio.create_task(execute_request(message))
                jobs[request_id] = task
                task.add_done_callback(lambda _task, key=request_id: jobs.pop(key, None))
        finally:
            for task in jobs.values():
                task.cancel()
            if jobs:
                await asyncio.gather(*jobs.values(), return_exceptions=True)


async def run(url: str, device_id: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"ws", "wss"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The first PC worker only connects to the local FRIDAY server.")
    while True:
        try:
            await _serve(url, device_id)
            print("FRIDAY PC worker disconnected cleanly. Retrying in 3 seconds.", file=sys.stderr)
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"FRIDAY PC worker disconnected: {exc}. Retrying in 3 seconds.", file=sys.stderr)
            await asyncio.sleep(3)


def main() -> None:
    if os.name != "nt":
        raise SystemExit("The PC worker currently supports Windows only.")
    parser = argparse.ArgumentParser(description="Connect this Windows session to FRIDAY.")
    parser.add_argument("--url", default="ws://127.0.0.1:8000/api/ws/device")
    parser.add_argument("--device-id", default="windows-primary")
    args = parser.parse_args()
    try:
        asyncio.run(run(args.url, args.device_id))
    except KeyboardInterrupt:
        print("FRIDAY PC worker stopped.")


if __name__ == "__main__":
    main()

