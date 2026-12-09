import itertools
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app import service
from app.models import CallEventIn

LIFECYCLE = ["initiated", "ringing", "in-progress", "completed"]


def make_event(call_id: str, status: str, second: int, event_id: str | None = None, **metadata) -> dict:
    return {
        "event_id": event_id or f"evt_{call_id}_{status}",
        "call_id": call_id,
        "status": status,
        "timestamp": f"2024-01-15T10:30:{second:02d}Z",
        "metadata": metadata,
    }


def lifecycle_events(call_id: str) -> list[dict]:
    return [make_event(call_id, status, i) for i, status in enumerate(LIFECYCLE)]


def count_events(engine, call_id: str) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT count(*) FROM call_events WHERE call_id = :c"), {"c": call_id}
        ).scalar_one()


# --- Duplicates -------------------------------------------------------------


def test_duplicate_event_is_recorded_once_and_reported(client, engine):
    event = make_event("call_dup", "ringing", 1)

    first = client.post("/webhooks/call-status", json=event)
    second = client.post("/webhooks/call-status", json=event)

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["duplicate"] is False and first.json()["applied"] is True
    assert second.json()["duplicate"] is True and second.json()["applied"] is False
    assert count_events(engine, "call_dup") == 1


def test_redelivered_old_event_does_not_roll_back_state(client):
    ringing = make_event("call_redeliver", "ringing", 1)
    client.post("/webhooks/call-status", json=ringing)
    client.post("/webhooks/call-status", json=make_event("call_redeliver", "completed", 5))

    # The provider retries the old ringing event after the call has completed.
    resp = client.post("/webhooks/call-status", json=ringing)

    assert resp.json()["duplicate"] is True
    assert client.get("/calls/call_redeliver").json()["status"] == "completed"


def test_same_event_id_with_different_payload_is_rejected(client):
    client.post("/webhooks/call-status", json=make_event("call_x", "ringing", 1, event_id="evt_1"))

    resp = client.post("/webhooks/call-status", json=make_event("call_x", "completed", 9, event_id="evt_1"))

    assert resp.status_code == 409
    assert client.get("/calls/call_x").json()["status"] == "ringing"


# --- Ordering ---------------------------------------------------------------


def test_completed_before_in_progress_stays_completed(client):
    completed = make_event("call_ooo", "completed", 30, duration_s=42)
    in_progress = make_event("call_ooo", "in-progress", 5)

    client.post("/webhooks/call-status", json=completed)
    resp = client.post("/webhooks/call-status", json=in_progress)

    assert resp.json()["duplicate"] is False
    assert resp.json()["applied"] is False  # recorded, but did not change state

    call = client.get("/calls/call_ooo").json()
    assert call["status"] == "completed"
    assert call["is_terminal"] is True
    assert call["last_event_id"] == completed["event_id"]
    assert call["metadata"] == {"duration_s": 42}

    # The late event is still kept in the history.
    statuses = [e["status"] for e in client.get("/calls/call_ooo/events").json()]
    assert statuses == ["in-progress", "completed"]


@pytest.mark.parametrize("order", list(itertools.permutations(range(len(LIFECYCLE)))))
def test_any_arrival_order_gives_the_same_final_state(client, order):
    call_id = "call_perm_" + "".join(map(str, order))
    events = lifecycle_events(call_id)

    for i in order:
        client.post("/webhooks/call-status", json=events[i])

    call = client.get(f"/calls/{call_id}").json()
    assert call["status"] == "completed"
    assert call["last_event_id"] == events[-1]["event_id"]


def test_state_reflects_furthest_status_received_so_far(client):
    client.post("/webhooks/call-status", json=make_event("call_partial", "ringing", 2))
    client.post("/webhooks/call-status", json=make_event("call_partial", "initiated", 1))

    assert client.get("/calls/call_partial").json()["status"] == "ringing"


@pytest.mark.parametrize("first_status", ["completed", "failed"])
def test_conflicting_terminal_events_resolve_by_timestamp_regardless_of_arrival(client, first_status):
    # Both are terminal; the one with the later provider timestamp wins.
    completed = make_event("call_term", "completed", 10)
    failed = make_event("call_term", "failed", 20)
    arrival = [completed, failed] if first_status == "completed" else [failed, completed]

    for event in arrival:
        client.post("/webhooks/call-status", json=event)

    assert client.get("/calls/call_term").json()["status"] == "failed"


# --- Concurrency ------------------------------------------------------------


def test_concurrent_duplicate_and_out_of_order_deliveries(engine):
    """Fire every event several times from parallel threads; state must still be correct."""
    call_ids = [f"call_conc_{n}" for n in range(10)]
    deliveries = [CallEventIn(**e) for cid in call_ids for e in lifecycle_events(cid)] * 3
    deliveries.reverse()  # worst case: terminal events first

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda ev: service.ingest_event(engine, ev), deliveries))

    # Exactly one non-duplicate delivery per distinct event.
    assert sum(not r.duplicate for r in results) == len(call_ids) * len(LIFECYCLE)
    for cid in call_ids:
        assert service.get_call(engine, cid).status == "completed"
        assert count_events(engine, cid) == len(LIFECYCLE)


# --- Validation and lookups -------------------------------------------------


def test_unknown_call_returns_404(client):
    assert client.get("/calls/does_not_exist").status_code == 404


def test_unknown_status_is_rejected(client):
    resp = client.post("/webhooks/call-status", json=make_event("call_bad", "answered", 1))
    assert resp.status_code == 422


def test_timestamp_without_timezone_is_rejected(client):
    event = make_event("call_naive", "ringing", 1)
    event["timestamp"] = "2024-01-15T10:30:00"
    assert client.post("/webhooks/call-status", json=event).status_code == 422
