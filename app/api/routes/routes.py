import asyncio

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect

from app.core.config import model_settings
from app.llm.state.state_manager import get_state_manager
from app.schemas.chat import (
    ApprovalDecision,
    ApprovalResult,
    ChatRequest,
    ChatResponse,
    PendingApproval,
)
from app.services.agent import FridayAgent
from app.services.auth import authenticate_websocket, require_auth
from app.services.devices import get_device_hub
from app.services.approvals import ApprovalBroker

router = APIRouter(prefix="/api")

# One broker for the process. A request opened by the WebSocket transport can
# be answered over REST and vice versa; there is only ever one pending set.
broker = ApprovalBroker(model_settings.approval_timeout_seconds)
device_hub = get_device_hub()
device_hub.timeout_seconds = model_settings.pc_action_timeout_seconds


@router.get("/health")
def health():
    return {"status": "ok", }


@router.get("/local-status", dependencies=[Depends(require_auth)])
async def local_status():
    """Report the active provider: reachability, model, and key status (never the key)."""
    state = get_state_manager()
    entry = state.selector.active()
    base = {
        "provider": entry.provider,
        "model": entry.id,
        "model_name": entry.model_name,
        "local_only": entry.is_local,
        "key_set": state.selector.has_key_for(entry.id),
    }
    try:
        data = await state.client.health()
    except Exception as exc:
        return {**base, "reachable": False, "ollama_reachable": False, "error": str(exc)}

    result = {**base, "reachable": True, "ollama_reachable": entry.is_local}
    if entry.is_local:
        names = {item.get("name") for item in data.get("models", [])}
        result["model_installed"] = state.config.ollama_model in names
    return result


@router.get("/devices", dependencies=[Depends(require_auth)])
def list_devices():
    """List authenticated device workers connected to this server process."""
    return device_hub.list_devices()


@router.get("/approvals", response_model=list[PendingApproval], dependencies=[Depends(require_auth)])
async def list_approvals():
    """Tool calls currently waiting on a human decision."""
    return broker.pending()


@router.post("/approvals/{approval_id}", response_model=ApprovalResult, dependencies=[Depends(require_auth)])
def resolve_approval(approval_id: str, decision: ApprovalDecision):
    """Answer a pending tool call.

    `recorded` is False when the id is unknown or was already answered, which
    includes a request that has expired into a denial.
    """
    recorded = broker.resolve(approval_id, decision.approved)
    return ApprovalResult(
        id=approval_id, approved=decision.approved, recorded=recorded
    )


@router.post("/chat", response_model=ChatResponse, dependencies=[Depends(require_auth)])
async def chat(request: ChatRequest):
    """Run one turn. Holds the connection while a mutating tool awaits approval.

    Poll `GET /api/approvals` and answer `POST /api/approvals/{id}` to release
    it. Unanswered requests expire as denials after FRIDAY_APPROVAL_TIMEOUT_SECONDS.
    """

    async def approve(tool: str, arguments: dict, risk_level: str = "R1") -> bool:
        request = broker.open(tool, arguments, risk_level=risk_level)
        return await broker.wait(request.id)

    agent = FridayAgent(approval_fn=approve)
    try:
        answer = await agent.chat(request.message)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return ChatResponse(response=answer, tool_events=agent.tool_events)


@router.websocket("/ws/chat")
async def ws_chat(websocket: WebSocket):
    """Interactive session: approval requests are pushed and answered in-band.

    Client sends  {"message": "..."}
    Server may send {"type": "approval_request", "id", "tool", "arguments"}
    Client replies  {"type": "approval_response", "id": "...", "approved": bool}
    Server sends    {"type": "final", "response": "...", "tool_events": [...]}

    One agent lives for the connection, so conversation memory persists across
    turns for the life of the socket.
    """
    if authenticate_websocket(websocket) is None:
        await websocket.close(code=1008, reason="Authentication required")
        return
    await websocket.accept()

    inbox: asyncio.Queue = asyncio.Queue()
    disconnected = asyncio.Event()
    active_turn: asyncio.Task | None = None

    async def approve(tool: str, arguments: dict, risk_level: str = "R1") -> bool:
        request = broker.open(tool, arguments, risk_level=risk_level)
        try:
            await websocket.send_json(
                {"type": "approval_request", **request.as_dict()}
            )
        except Exception:
            # Socket is gone; nobody can answer, so it is a denial.
            broker.resolve(request.id, False)
        return await broker.wait(request.id)

    agent = FridayAgent(approval_fn=approve)

    async def reader():
        """Sole reader of the socket: routes decisions to the broker, rest to the inbox."""
        nonlocal active_turn
        try:
            while True:
                data = await websocket.receive_json()
                if data.get("type") == "approval_response":
                    approved = data.get("approved")
                    if isinstance(approved, bool):
                        broker.resolve(str(data.get("id")), approved)
                elif data.get("type") == "cancel":
                    if active_turn is not None and not active_turn.done():
                        active_turn.cancel()
                else:
                    await inbox.put(data)
        except (WebSocketDisconnect, RuntimeError, ValueError):
            pass
        finally:
            disconnected.set()
            await inbox.put(None)

    reader_task = asyncio.create_task(reader())
    try:
        while True:
            data = await inbox.get()
            if data is None:
                break

            message = str(data.get("message") or "").strip()
            if not message:
                await websocket.send_json(
                    {"type": "error", "detail": "message must be a non-empty string"}
                )
                continue

            try:
                active_turn = asyncio.create_task(agent.chat(message))
                answer = await active_turn
            except asyncio.CancelledError:
                if disconnected.is_set():
                    break
                await websocket.send_json(
                    {"type": "cancelled", "response": "FRIDAY stopped the active turn.", "tool_events": agent.tool_events}
                )
                continue
            except Exception as exc:
                if disconnected.is_set():
                    break
                await websocket.send_json({"type": "error", "detail": str(exc)})
                continue
            finally:
                active_turn = None

            if disconnected.is_set():
                break
            await websocket.send_json(
                {
                    "type": "final",
                    "response": answer,
                    "tool_events": agent.tool_events,
                }
            )
    finally:
        reader_task.cancel()


@router.websocket("/ws/device")
async def ws_device(websocket: WebSocket):
    """Authenticated local worker channel for typed PC actions.

    First message: {"type":"authenticate","token":"..."}
    Second message: {"type":"register","device_id":"...","capabilities":[...]}
    The worker then receives execute requests and returns result messages.
    """
    host = websocket.client.host if websocket.client else ""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        await websocket.close(code=1008, reason="PC workers must connect from this machine")
        return
    await websocket.accept()
    connection = None
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        token = auth.get("token") if isinstance(auth, dict) and auth.get("type") == "authenticate" else None
        if not isinstance(token, str) or not device_hub.authenticate(token):
            await websocket.close(code=1008, reason="PC worker authentication failed")
            return
        await websocket.send_json({"type": "authenticated"})

        registration = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        if not isinstance(registration, dict) or registration.get("type") != "register":
            await websocket.close(code=1008, reason="PC worker registration required")
            return
        capabilities = registration.get("capabilities", [])
        if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
            await websocket.close(code=1008, reason="Invalid capability list")
            return
        try:
            connection = device_hub.attach(
                str(registration.get("device_id", "")), capabilities, websocket
            )
        except ValueError as exc:
            await websocket.close(code=1008, reason=str(exc))
            return
        await websocket.send_json({
            "type": "registered",
            "device_id": connection.device_id,
            "capabilities": sorted(connection.capabilities),
        })

        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict) or message.get("type") != "result":
                await websocket.send_json({"type": "error", "detail": "Expected a result message."})
                continue
            request_id = message.get("request_id")
            if not isinstance(request_id, str):
                continue
            device_hub.complete(
                connection.device_id,
                request_id,
                output=str(message.get("output", "")),
                error=str(message.get("error", "")),
            )
    except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError, ValueError):
        pass
    finally:
        if connection is not None:
            device_hub.detach(connection)
