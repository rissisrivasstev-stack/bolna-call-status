-- Append-only log of every distinct event we have accepted.
-- event_id is the primary key, so the database itself rejects duplicates.
CREATE TABLE IF NOT EXISTS call_events (
    event_id     TEXT PRIMARY KEY,
    call_id      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('initiated', 'ringing', 'in-progress', 'completed', 'failed')),
    event_ts     TIMESTAMPTZ NOT NULL,
    metadata     JSONB NOT NULL DEFAULT '{}'::jsonb,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS call_events_call_id_idx ON call_events (call_id, event_ts);

-- Current state of each call: a projection of call_events that only ever moves forward.
CREATE TABLE IF NOT EXISTS calls (
    call_id        TEXT PRIMARY KEY,
    status         TEXT NOT NULL,
    status_rank    SMALLINT NOT NULL,
    status_ts      TIMESTAMPTZ NOT NULL,
    last_event_id  TEXT NOT NULL REFERENCES call_events (event_id),
    metadata       JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
