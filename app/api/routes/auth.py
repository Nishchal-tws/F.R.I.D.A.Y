"""Authentication endpoints for single-owner local FRIDAY."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.services.auth import AuthError, _extract_bearer, get_auth_service, require_auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthCredentials(BaseModel):
    email: str
    password: str
    device_name: str = "desktop"


@router.get("/status")
def auth_status():
    """Public check so clients know whether first-run signup is still needed."""
    return {"setup_complete": get_auth_service().is_setup_complete()}


@router.post("/signup")
def signup(payload: AuthCredentials):
    """First-run owner signup. Closes permanently once the owner account exists."""
    try:
        return get_auth_service().signup(payload.email, payload.password, payload.device_name)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/login")
def login(payload: AuthCredentials):
    """Sign in with email and password and receive a revocable device session token."""
    try:
        return get_auth_service().login(payload.email, payload.password, payload.device_name)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/me")
def me(session: dict = Depends(require_auth)):
    """Return the signed-in owner and current device session."""
    return session


@router.post("/logout")
def logout(request: Request, _session: dict = Depends(require_auth)):
    """Revoke the current device session token."""
    token = _extract_bearer(request.headers.get("authorization")) or ""
    revoked = get_auth_service().logout(token)
    return {"revoked": revoked}


@router.post("/logout-all")
def logout_all(_session: dict = Depends(require_auth)):
    """Revoke every active device session."""
    count = get_auth_service().logout_all()
    return {"revoked_sessions": count}
