from fastapi import APIRouter, Depends, HTTPException, Query

from app.llm.providers.base import ModelKeyMissing
from app.llm.state.state_manager import get_state_manager
from app.schemas.models import (
    KeyStatusResponse,
    ModelOut,
    SetActiveModelRequest,
    SetKeyRequest,
)
from app.services.auth import require_auth

router = APIRouter(
    prefix="/api/models",
    tags=["models"],
    dependencies=[Depends(require_auth)],
)


def _to_model_out(entry, *, active_id: str, key_set: bool) -> ModelOut:
    return ModelOut(
        id=entry.id,
        label=entry.label,
        provider=entry.provider,
        model_name=entry.model_name,
        requires_key=entry.requires_key,
        is_local=entry.is_local,
        deprecated=entry.deprecated,
        key_set=key_set,
        active=(entry.id == active_id),
    )


@router.get("", response_model=list[ModelOut])
def list_models(
    provider: str | None = Query(default=None),
    include_deprecated: bool = Query(default=True),
):
    """List registered models with key_set status (never returns API keys)."""
    state = get_state_manager()
    active_id = state.selector.active().id
    entries = state.registry.list_models(
        provider=provider, include_deprecated=include_deprecated
    )
    return [
        _to_model_out(
            entry,
            active_id=active_id,
            key_set=state.selector.has_key_for(entry.id),
        )
        for entry in entries
    ]


@router.put("/active", response_model=ModelOut)
def set_active_model(request: SetActiveModelRequest):
    """Switch the active model. Refuses cloud models that have no API key set."""
    state = get_state_manager()
    try:
        entry = state.set_active_model(request.model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ModelKeyMissing as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": exc.code,
                "message": str(exc),
                "model_id": exc.model_id,
                "provider": exc.provider,
            },
        ) from exc

    return _to_model_out(
        entry,
        active_id=entry.id,
        key_set=state.selector.has_key_for(entry.id),
    )


@router.put("/{model_id}/key", response_model=KeyStatusResponse)
def set_model_key(model_id: str, request: SetKeyRequest):
    """Save or replace the API key for a model's provider. Never echoes the key."""
    state = get_state_manager()
    try:
        entry = state.registry.get(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not entry.requires_key:
        raise HTTPException(
            status_code=400,
            detail=f"Model '{entry.id}' does not require an API key.",
        )

    try:
        state.key_store.set_key(entry.provider, request.api_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return KeyStatusResponse(
        model_id=entry.id,
        provider=entry.provider,
        key_set=state.key_store.has_key(entry.provider),
    )


@router.delete("/{model_id}/key", response_model=KeyStatusResponse)
def delete_model_key(model_id: str):
    """Delete the saved API key for a model's provider."""
    state = get_state_manager()
    try:
        entry = state.registry.get(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not entry.requires_key:
        raise HTTPException(
            status_code=400,
            detail=f"Model '{entry.id}' does not use an API key.",
        )

    state.key_store.delete_key(entry.provider)
    return KeyStatusResponse(
        model_id=entry.id,
        provider=entry.provider,
        key_set=state.key_store.has_key(entry.provider),
    )
