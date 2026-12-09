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

## Tests

`tests/test_call_status.py` runs against real Postgres (not SQLite, because the
behaviour under test depends on Postgres's `ON CONFLICT` and row locking):

- duplicate delivery is stored once and reported as a duplicate
- a redelivered old event doesn't roll state back
- the same `event_id` with a different payload returns 409
- `completed` before `in-progress` stays `completed`, and the late event is kept in the history
- all 24 arrival orders of `initiated → ringing → in-progress → completed` end in `completed`
- conflicting terminal events resolve the same way whichever arrives first
- 120 concurrent deliveries (10 calls × 4 events × 3 copies, terminal events first) from 16 threads give the correct final state and exactly one stored row per event
- validation: unknown status, naive timestamp, unknown call

As a sanity check, removing the `WHERE` guard from the upsert makes 22 of the 35 tests fail.

## Known gaps

- **`metadata` on the call is the winning event's metadata.** It is not merged across events, so fields sent only on `initiated` (e.g. phone numbers) aren't on the call once it completes. The full set is available from `/calls/{id}/events`. Merging is easy to add once we know which fields matter.
- **No webhook authentication.** In production I'd verify the provider's signature (HMAC over the raw body) before parsing.
- **Schema is created at startup** with `CREATE TABLE IF NOT EXISTS`. A real deployment would use Alembic migrations.
- **No retention** on `call_events`. At volume it would need partitioning by time, or archiving.
- **Statuses outside the five listed are rejected (422).** A real provider may add statuses such as `busy` or `no-answer`. Those need a deliberate decision about their rank, not a silent default.
- **No observability** beyond the 409. I'd add metrics for duplicate rate, late-event rate and terminal conflicts.

## One thing I'd do differently with more time

**Stop relying on provider timestamps to settle terminal conflicts, and surface those conflicts.**
Right now, if a call gets both `completed` and `failed`, the later timestamp silently wins.
The rank rule makes everything else robust to clock skew, but this one case still trusts the
provider's clock, and it is exactly the case a human should look at.
With more time I'd:

1. use a per-call sequence number from the provider if one exists (many providers send one) and fall back to timestamp only when it doesn't
2. record a `conflict` flag on the call, expose it in the API and emit a metric, so these calls get reviewed instead of resolved invisibly

## Time box

About 4 hours. The extras above were left as notes rather than built.
