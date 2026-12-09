# Call status service

A small FastAPI + PostgreSQL service that receives call status webhooks and answers
"what state is this call in right now?". It handles events that arrive twice or in the wrong order.

## Run it

Prerequisites: Python 3.10+ and a running PostgreSQL. On macOS, for example:
`brew install postgresql@16 && brew services start postgresql@16`.

```bash
./start.sh
```

That one command creates a `.venv`, installs dependencies, creates the `calls`
database if it doesn't exist, creates the tables, and starts the API on
http://localhost:8000. Interactive docs are at http://localhost:8000/docs.

Run the tests. They use a separate `calls_test` database, which is created automatically:

```bash
.venv/bin/pytest -v
```

By default the service connects to `localhost:5432` as your OS user with no password,
which matches a default Homebrew or Postgres.app install. To connect differently, set:

```bash
export DATABASE_URL=postgresql+psycopg://user:password@host:5432/calls
export TEST_DATABASE_URL=postgresql+psycopg://user:password@host:5432/calls_test
```

`PORT` and `HOST` change where the API listens.

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/webhooks/call-status` | Accept an event (the payload from the brief) |
| `GET` | `/calls/{call_id}` | Current state of a call |
| `GET` | `/calls/{call_id}/events` | Every distinct event received for the call, ordered by event time |
| `GET` | `/health` | Liveness + DB check |

```bash
curl -X POST localhost:8000/webhooks/call-status -H 'content-type: application/json' -d '{
  "event_id": "evt_abc123", "call_id": "call_xyz", "status": "completed",
  "timestamp": "2024-01-15T10:30:00Z", "metadata": {"duration": 42}
}'
```

```json
{
  "event_id": "evt_abc123",
  "duplicate": false,
  "applied": true,
  "call": {
    "call_id": "call_xyz",
    "status": "completed",
    "is_terminal": true,
    "status_timestamp": "2024-01-15T10:30:00Z",
    "last_event_id": "evt_abc123",
    "metadata": {"duration": 42},
    "first_seen_at": "...",
    "updated_at": "..."
  }
}
```

The webhook responses:

- **200** for every valid event, including duplicates and late events. `duplicate` and `applied` tell you what happened. Providers retry on non-2xx, so a duplicate must not return an error or it will keep being redelivered.
- **409** if an `event_id` we have already stored arrives with a *different* payload. That is a provider bug or an ID collision, and silently accepting either version would hide it.
- **422** for invalid payloads: an unknown status, or a timestamp without a timezone.

## Data model

Two tables (`app/schema.sql`):

- **`call_events`**: an append-only log of every distinct event, with `event_id` as the primary key. It is the source of truth and supports auditing and debugging.
- **`calls`**: one row per call holding its current state. It is a projection of `call_events` that only moves forward. Reads are a single primary-key lookup.

## How duplicates are handled

The event is inserted with `INSERT … ON CONFLICT (event_id) DO NOTHING RETURNING event_id`.
If no row comes back, we have seen this event before. We skip the state update and return
`duplicate: true` with the current state.

The unique constraint enforces this inside the database, not in application code. Two
copies of the same event arriving at the same moment are still handled correctly: the
second insert waits on the first transaction, then sees the conflict. (The concurrency
test checks this.)

## How ordering is handled

Arrival order is never trusted. Each status has a rank in the lifecycle:

```
initiated (0) → ringing (1) → in-progress (2) → completed / failed (3)
```

The `calls` row is written with one conditional upsert:

```sql
INSERT INTO calls AS c (…) VALUES (…)
ON CONFLICT (call_id) DO UPDATE SET …
WHERE (EXCLUDED.status_rank, EXCLUDED.status_ts, EXCLUDED.last_event_id)
    > (c.status_rank, c.status_ts, c.last_event_id)
```

So an event only replaces the current state if it is further along the lifecycle.
`completed` followed by a late `in-progress` leaves the call `completed`. The late
event is still stored in `call_events` and returned with `applied: false`.

Why rank first and timestamp second:

- **Rank is the primary key** because the lifecycle is monotonic: a call cannot go back from `completed` to `ringing`. Rank also doesn't depend on provider clocks, which can be skewed or share the same second across events.
- **Timestamp breaks ties within a rank.** In practice that only matters when `completed` and `failed` both arrive for one call: the later one wins. `event_id` is the last tie-breaker, so the result is deterministic.
- **It's atomic.** The comparison runs inside Postgres under the row lock taken by `ON CONFLICT`. Concurrent events for the same call can't both read the old state and overwrite each other, and no explicit locking or `SELECT … FOR UPDATE` round trip is needed.

Because the rule is a total order over events, the final state is the same whatever order
events arrive in. The tests check all 24 orderings of a normal call lifecycle.

