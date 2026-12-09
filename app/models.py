from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

Status = Literal["initiated", "ringing", "in-progress", "completed", "failed"]

# Position of each status in the call lifecycle. A call's state may only move
# to a status with a higher rank. completed and failed are both terminal and
# share a rank, so a conflict between them is settled by timestamp (see service.py).
STATUS_RANK: dict[str, int] = {
    "initiated": 0,
    "ringing": 1,
    "in-progress": 2,
    "completed": 3,
    "failed": 3,
}
TERMINAL_STATUSES = frozenset({"completed", "failed"})


class CallEventIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=255)
    call_id: str = Field(min_length=1, max_length=255)
    status: Status
    # AwareDatetime rejects timestamps without a timezone, which we could
    # not compare reliably against other events.
    timestamp: AwareDatetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class CallState(BaseModel):
    call_id: str
    status: Status
    is_terminal: bool
    status_timestamp: datetime
    last_event_id: str
    metadata: dict[str, Any]
    first_seen_at: datetime
    updated_at: datetime


class IngestResult(BaseModel):
    event_id: str
    duplicate: bool = Field(description="True if this event_id had already been received.")
    applied: bool = Field(description="True if this event changed the call's current state.")
    call: CallState


class CallEventOut(BaseModel):
    event_id: str
    call_id: str
    status: Status
    timestamp: datetime
    metadata: dict[str, Any]
    received_at: datetime
