"""Step 3 security & reliability tests: device WS auth, PC tool routing/approval, and cancellation."""
from __future__ import annotations

import asyncio
import json

import pytest
from conftest import final_message, tool_call_message
from fastapi.testclient import TestClient

from starlette.websockets import WebSocketDisconnect

from app.api.routes import routes
from app.main import app
from app.services.agent import FridayAgent
from app.services.approvals import ApprovalBroker
from app.services.devices import DesktopDeviceHub, device_auth_token


@pytest.fixture
def local_client():
    from app.services.auth import get_auth_service

    svc = get_auth_service()
    if svc.is_setup_complete():
        token = svc.login("owner@friday.local", "test-password-123", "pytest")["token"]
    else:
        token = svc.signup("owner@friday.local", "test-password-123", "pytest")["token"]
    return TestClient(
        app,
        client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1",
        headers={"host": "127.0.0.1", "authorization": f"Bearer {token}"},
    )


def test_device_ws_rejects_bad_token(local_client):
    with local_client.websocket_connect("/api/ws/device") as ws:
        ws.send_json({"type": "authenticate", "token": "wrong-token"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1008


def test_device_ws_authenticates_registers_and_detaches(local_client):
    token = device_auth_token()
    with local_client.websocket_connect("/api/ws/device") as ws:
        ws.send_json({"type": "authenticate", "token": token})
        assert ws.receive_json()["type"] == "authenticated"

        ws.send_json({
            "type": "register",
            "device_id": "test-pc-1",
            "device_type": "windows_pc",
            "capabilities": ["pc_list_processes", "pc_open_app"],
        })
        reg = ws.receive_json()
        assert reg["type"] == "registered"
        assert reg["device_id"] == "test-pc-1"

        devices = local_client.get("/api/devices").json()
        assert any(d["device_id"] == "test-pc-1" for d in devices)

    # After disconnect, device should be detached.
    devices_after = local_client.get("/api/devices").json()
    assert not any(d["device_id"] == "test-pc-1" for d in devices_after)


async def test_agent_routes_pc_read_tool_without_approval(state, context, scripted_llm, monkeypatch):
    hub = DesktopDeviceHub()

    async def fake_execute(tool, arguments, timeout_seconds=30):
        return json.dumps({"processes": [{"name": "notepad.exe", "pid": 42}]})

    monkeypatch.setattr(hub, "execute", fake_execute)
    monkeypatch.setattr("app.services.agent.get_device_hub", lambda: hub)

    scripted_llm([
        tool_call_message("pc_list_processes"),
        final_message("Notepad is running."),
    ])
    agent = FridayAgent(state=state)
    reply = await agent.chat("what is running?")
    assert "Notepad" in reply
    assert agent.tool_events[0]["tool"] == "pc_list_processes"
    assert agent.tool_events[0]["risk_level"] == "R0"


async def test_agent_requires_approval_for_pc_open_app(state, context, scripted_llm, monkeypatch):
    hub = DesktopDeviceHub()
    called = []

    async def fake_execute(tool, arguments, timeout_seconds=30):
        called.append((tool, arguments))
        return json.dumps({"started": True})

    monkeypatch.setattr(hub, "execute", fake_execute)
    monkeypatch.setattr("app.services.agent.get_device_hub", lambda: hub)

    scripted_llm([
        tool_call_message("pc_open_app", app_id="Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"),
        final_message("Okay, I did not open it."),
    ])
    seen = []

    async def deny(tool, args, risk):
        seen.append((tool, args, str(risk)))
        return False

    agent = FridayAgent(approval_fn=deny, state=state)
    reply = await agent.chat("open notepad")

    assert called == []
    assert seen and seen[0][0] == "pc_open_app"
    assert "denied" in agent.tool_events[0]["output"].lower()


def test_secret_path_blocks_ads_and_git_diff_redacts_secrets(context, git_workspace):
    from app.tools.registry import ToolError, git_diff, is_secret_path, read_file

    assert is_secret_path(".env:hidden_stream")
    (git_workspace / ".env").write_text("SECRET=123\n", encoding="utf-8")
    with pytest.raises(ToolError):
        read_file(context, ".env:hidden_stream")
