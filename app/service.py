"""Event ingestion and call-state queries.

Two rules keep the state correct regardless of how events arrive:

1. Duplicates: every event is inserted into call_events with
   ON CONFLICT (event_id) DO NOTHING. If nothing was inserted, we have seen
   this event before and it is not applied again.

2. Ordering: the calls row is updated with a single conditional upsert that
   only overwrites the current state when the incoming event sorts strictly
   after it by (status_rank, event timestamp, event_id). The comparison runs
   inside Postgres while it holds the row lock, so concurrent deliveries for
   the same call cannot interleave and lose an update.
"""

import json

from sqlalchemy import Connection, Engine, text

from .models import STATUS_RANK, TERMINAL_STATUSES, CallEventIn, CallEventOut, CallState, IngestResult


class EventConflictError(Exception):
    """Same event_id was received before with a different payload."""


_INSERT_EVENT = text(
    """
    INSERT INTO call_events (event_id, call_id, status, event_ts, metadata)
    VALUES (:event_id, :call_id, :status, :ts, CAST(:metadata AS jsonb))
    ON CONFLICT (event_id) DO NOTHING
    RETURNING event_id
    """
)

_SELECT_EVENT = text(
    """
    SELECT event_id, call_id, status, event_ts, metadata, received_at
    FROM call_events WHERE event_id = :event_id
    """
)

# The WHERE clause is the ordering rule. When it is false, ON CONFLICT DO
# UPDATE updates nothing and RETURNING yields no row, which tells us the
# event was recorded but not applied.
_UPSERT_CALL = text(
    """
    INSERT INTO calls AS c (call_id, status, status_rank, status_ts, last_event_id, metadata)
    VALUES (:call_id, :status, :rank, :ts, :event_id, CAST(:metadata AS jsonb))
    ON CONFLICT (call_id) DO UPDATE SET
        status        = EXCLUDED.status,
        status_rank   = EXCLUDED.status_rank,
        status_ts     = EXCLUDED.status_ts,
        last_event_id = EXCLUDED.last_event_id,
        metadata      = EXCLUDED.metadata,
        updated_at    = now()
    WHERE (EXCLUDED.status_rank, EXCLUDED.status_ts, EXCLUDED.last_event_id)
        > (c.status_rank, c.status_ts, c.last_event_id)
    RETURNING c.call_id
    """
)

_SELECT_CALL = text(
    """
    SELECT call_id, status, status_ts, last_event_id, metadata, first_seen_at, updated_at
    FROM calls WHERE call_id = :call_id
    """
)

_SELECT_CALL_EVENTS = text(
    """
    SELECT event_id, call_id, status, event_ts, metadata, received_at
    FROM call_events WHERE call_id = :call_id
    ORDER BY event_ts, received_at
    """
)


def ingest_event(engine: Engine, event: CallEventIn) -> IngestResult:
    params = {
        "event_id": event.event_id,
        "call_id": event.call_id,
        "status": event.status,
        "rank": STATUS_RANK[event.status],
        "ts": event.timestamp,
        "metadata": json.dumps(event.metadata),
    }

    with engine.begin() as conn:
        inserted = conn.execute(_INSERT_EVENT, params).first()

        if inserted is None:
            _ensure_same_payload(conn, event)
            # The first delivery wrote the calls row in the same transaction
            # as its event row, so it is always present here.
            call = _require_call(conn, event.call_id)
            return IngestResult(event_id=event.event_id, duplicate=True, applied=False, call=call)

        applied = conn.execute(_UPSERT_CALL, params).first() is not None
        call = _require_call(conn, event.call_id)
        return IngestResult(event_id=event.event_id, duplicate=False, applied=applied, call=call)


def get_call(engine: Engine, call_id: str) -> CallState | None:
    with engine.connect() as conn:
        return _fetch_call(conn, call_id)


def list_call_events(engine: Engine, call_id: str) -> list[CallEventOut]:
    with engine.connect() as conn:
        rows = conn.execute(_SELECT_CALL_EVENTS, {"call_id": call_id}).mappings().all()
    return [
        CallEventOut(
            event_id=r["event_id"],
            call_id=r["call_id"],
            status=r["status"],
            timestamp=r["event_ts"],
            metadata=r["metadata"],
            received_at=r["received_at"],
        )
        for r in rows
    ]


def _fetch_call(conn: Connection, call_id: str) -> CallState | None:
    row = conn.execute(_SELECT_CALL, {"call_id": call_id}).mappings().first()
    if row is None:
        return None
    return CallState(
        call_id=row["call_id"],
        status=row["status"],
        is_terminal=row["status"] in TERMINAL_STATUSES,
        status_timestamp=row["status_ts"],
        last_event_id=row["last_event_id"],
        metadata=row["metadata"],
        first_seen_at=row["first_seen_at"],
        updated_at=row["updated_at"],
    )


def _require_call(conn: Connection, call_id: str) -> CallState:
    call = _fetch_call(conn, call_id)
    if call is None:
        raise RuntimeError(f"calls row missing for {call_id!r}")
    return call


def _ensure_same_payload(conn: Connection, event: CallEventIn) -> None:
    existing = conn.execute(_SELECT_EVENT, {"event_id": event.event_id}).mappings().one()
    same = (
        existing["call_id"] == event.call_id
        and existing["status"] == event.status
        and existing["event_ts"] == event.timestamp
        and existing["metadata"] == event.metadata
    )
    if not same:
        raise EventConflictError(event.event_id)
