from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ShipmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    capacity: int = Field(ge=0, le=500)


class LoadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    trays: int = Field(ge=1, le=500)
    event_key: str = Field(min_length=1, max_length=96)


class CorrectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: int = Field(ge=0, le=10000)
    tray_pool: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    shortage_trays: int = Field(ge=0, le=300)
    received_trays: int = Field(ge=0, le=500)
    signed: int = Field(ge=0, le=1)
    vehicle_received_trays: int | None = Field(default=None, ge=0, le=1500)


class ShipmentEventItem(BaseModel):
    seq: int
    event_type: str
    event_key: str | None
    record_id: str | None
    trays: int | None
    created_at: datetime | None = None
