"""Local desktop worker protocol and launch guard tests."""

import asyncio
import json
import time

import pytest

from app.services.devices import DesktopDeviceHub, PC_TOOL_NAMES


class FakeWebSocket:
    def __init__(self):
        self.messages = []

    async def send_json(self, payload):
        self.messages.append(payload)


async def test_hub_routes_and_completes_a_typed_action():
    hub = DesktopDeviceHub(timeout_seconds=1)
    socket = FakeWebSocket()
    connection = hub.attach("windows-primary", ["pc_list_apps", "run_shell"], socket)

    pending = asyncio.create_task(hub.execute("pc_list_apps", {}))
    await asyncio.sleep(0)
    request = socket.messages[0]

    assert request["type"] == "execute"
    assert connection.capabilities == frozenset({"pc_list_apps"})
    assert hub.complete("windows-primary", request["request_id"], output='[{"name":"Firefox"}]')
    assert await pending == '[{"name":"Firefox"}]'


async def test_hub_rejects_a_result_from_another_device():
    hub = DesktopDeviceHub(timeout_seconds=1)
    socket = FakeWebSocket()
    hub.attach("windows-primary", ["pc_list_processes"], socket)
    pending = asyncio.create_task(hub.execute("pc_list_processes", {}))
    await asyncio.sleep(0)
    request_id = socket.messages[0]["request_id"]

    assert not hub.complete("other-device", request_id, output="forged")
    hub.complete("windows-primary", request_id, output="[]")
    assert await pending == "[]"


async def test_hub_cancels_timed_out_worker_requests():
    hub = DesktopDeviceHub(timeout_seconds=0.01)
    socket = FakeWebSocket()
    hub.attach("windows-primary", ["pc_list_apps"], socket)

    with pytest.raises(TimeoutError, match="timed out"):
        await hub.execute("pc_list_apps", {})

    assert socket.messages[-1]["type"] == "cancel"
    assert socket.messages[-1]["request_id"] == socket.messages[0]["request_id"]


async def test_detaching_a_worker_fails_pending_calls():
    hub = DesktopDeviceHub(timeout_seconds=1)
    socket = FakeWebSocket()
    connection = hub.attach("windows-primary", ["pc_list_apps"], socket)
    pending = asyncio.create_task(hub.execute("pc_list_apps", {}))
    await asyncio.sleep(0)

    hub.detach(connection)
    with pytest.raises(ConnectionError, match="disconnected"):
        await pending


def test_device_capability_set_contains_only_typed_pc_tools():
    assert "pc_list_apps" in PC_TOOL_NAMES
    assert "run_shell" not in PC_TOOL_NAMES
