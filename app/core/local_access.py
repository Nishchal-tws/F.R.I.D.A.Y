"""ASGI guard for the local-only FRIDAY control plane."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse


def _is_loopback_address(value: str | None) -> bool:
    if not value:
        return False
    if value.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_loopback or bool(
        isinstance(address, ipaddress.IPv6Address)
        and address.ipv4_mapped
        and address.ipv4_mapped.is_loopback
    )


def _local_host_header(value: str | None) -> bool:
    if not value:
        return False
    try:
        hostname = urlsplit(f"//{value}").hostname
    except ValueError:
        return False
    return _is_loopback_address(hostname)


def _local_origin(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and _is_loopback_address(parsed.hostname)


class LocalOnlyMiddleware:
    """Reject non-loopback clients and browser origins from other sites.

    Requests without an Origin are supported for local CLI and native clients.
    Browser clients must run from a loopback origin, which blocks ordinary
    cross-site requests and WebSockets from websites open in the same browser.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        peer_host = client[0] if client else None
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        allowed = (
            _is_loopback_address(peer_host)
            and _local_host_header(headers.get("host"))
            and (origin is None or _local_origin(origin))
        )
        if allowed:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "FRIDAY accepts local connections only"})
            return

        response = JSONResponse(
            {"detail": "FRIDAY accepts local connections only"}, status_code=403
        )
        await response(scope, receive, send)
