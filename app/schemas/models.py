from pydantic import BaseModel, Field


class ModelOut(BaseModel):
    id: str
    label: str
    provider: str
    model_name: str
    requires_key: bool
    is_local: bool
    deprecated: bool
    key_set: bool
    active: bool


class SetActiveModelRequest(BaseModel):
    model_id: str = Field(min_length=1)


class SetKeyRequest(BaseModel):
    api_key: str = Field(min_length=1)


class KeyStatusResponse(BaseModel):
    model_id: str
    provider: str
    key_set: bool
