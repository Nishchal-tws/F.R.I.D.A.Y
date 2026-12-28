"""Authenticated in-process registry for local PC workers."""
from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from dotenv import load_dotenv
from fastapi import WebSocket

from app.core.paths import user_data_dir

PC_TOOL_NAMES = frozenset({"pc_list_processes", "pc_list_windows", "pc_list_apps", "pc_open_app"})


def device_auth_token() -> str:
    """Read or create the shared local-worker token outside the workspace."""
    load_dotenv()
    configured = os.getenv("FRIDAY_DEVICE_TOKEN", "").strip()
    if configured:
        return configured

    token_path = user_data_dir() / "device.token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        token = secrets.token_urlsafe(32)
        with token_path.open("x", encoding="utf-8") as handle:
            handle.write(token)
        if os.name != "nt":
            token_path.chmod(0o600)
        return token
    except FileExistsError:
        return token_path.read_text(encoding="utf-8").strip()


@dataclass
class DeviceConnection:
    device_id: str
    capabilities: frozenset[str]
    websocket: WebSocket
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class DesktopDeviceHub:
    """Route typed tool calls to one authenticated desktop worker connection."""

    def __init__(self, timeout_seconds: int = 30, max_pending_per_device: int = 4):
        self.timeout_seconds = timeout_seconds
        self.max_pending_per_device = max_pending_per_device
        self._devices: dict[str, DeviceConnection] = {}
        self._pending: dict[str, tuple[str, asyncio.Future[str]]] = {}

    def authenticate(self, candidate: str) -> bool:
        return hmac.compare_digest(device_auth_token(), candidate)

    def attach(self, device_id: str, capabilities: list[str], websocket: WebSocket) -> DeviceConnection:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", device_id):
            raise ValueError("device_id may contain only letters, numbers, dot, underscore, and hyphen")
        if device_id in self._devices:
            raise ValueError(f"device '{device_id}' is already connected")
        granted = frozenset(capabilities) & PC_TOOL_NAMES
        connection = DeviceConnection(device_id, granted, websocket)
        self._devices[device_id] = connection
        return connection

    def detach(self, connection: DeviceConnection) -> None:
        if self._devices.get(connection.device_id) is connection:
            self._devices.pop(connection.device_id, None)
        for request_id, (device_id, future) in list(self._pending.items()):
            if device_id == connection.device_id and not future.done():
                future.set_exception(ConnectionError("PC worker disconnected"))
                self._pending.pop(request_id, None)

    def list_devices(self) -> list[dict[str, Any]]:
        return [
            {"device_id": item.device_id, "capabilities": sorted(item.capabilities), "connected": True}
            for item in self._devices.values()
        ]

    async def execute(self, tool: str, arguments: dict) -> str:
        candidates = [device for device in self._devices.values() if tool in device.capabilities]
        if not candidates:
            raise ConnectionError(f"No connected PC worker advertises '{tool}'.")
        device = candidates[0]
        pending_count = sum(1 for device_id, _ in self._pending.values() if device_id == device.device_id)
        if pending_count >= self.max_pending_per_device:
            raise RuntimeError("PC worker is busy. Retry after the current actions finish.")
        request_id = uuid.uuid4().hex
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = (device.device_id, future)
        try:
            async with device.send_lock:
                await device.websocket.send_json({
                    "type": "execute",
                    "request_id": request_id,
                    "tool": tool,
                    "arguments": arguments,
                })
            return await asyncio.wait_for(future, timeout=self.timeout_seconds)
        except asyncio.CancelledError:
            try:
                async with device.send_lock:
                    await device.websocket.send_json({"type": "cancel", "request_id": request_id})
            except Exception:
                pass
            raise
        except asyncio.TimeoutError as exc:
            try:
                async with device.send_lock:
                    await device.websocket.send_json({"type": "cancel", "request_id": request_id})
            except Exception:
                pass
            raise TimeoutError(f"PC action '{tool}' timed out.") from exc
        finally:
            self._pending.pop(request_id, None)

    def complete(self, device_id: str, request_id: str, *, output: str = "", error: str = "") -> bool:
        pending = self._pending.get(request_id)
        if pending is None or pending[0] != device_id:
            return False
        future = pending[1]
        if future.done():
            return False
        if error:
            future.set_exception(RuntimeError(error[:1000]))
        else:
            future.set_result(output[:20000])
        return True


_device_hub: DesktopDeviceHub | None = None


def get_device_hub() -> DesktopDeviceHub:
    global _device_hub
    if _device_hub is None:
        _device_hub = DesktopDeviceHub()
    return _device_hub

