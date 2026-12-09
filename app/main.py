from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import Engine, text

from . import service
from .db import init_schema, make_engine
from .models import CallEventIn, CallEventOut, CallState, IngestResult


def create_app(engine: Engine | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = engine or make_engine()
        init_schema(app.state.engine)
        yield
        if engine is None:
            app.state.engine.dispose()

    app = FastAPI(title="Call status service", lifespan=lifespan)

    def _engine(request: Request) -> Engine:
        return request.app.state.engine

    # Endpoints are plain `def`: FastAPI runs them in a threadpool, which suits
    # the synchronous psycopg driver.

    @app.post("/webhooks/call-status", response_model=IngestResult)
    def receive_call_status(event: CallEventIn, request: Request) -> IngestResult:
        """Accept a call status event. Safe to retry: duplicates return 200 and change nothing."""
        try:
            return service.ingest_event(_engine(request), event)
        except service.EventConflictError:
            raise HTTPException(
                status_code=409,
                detail=f"event_id {event.event_id!r} was already received with a different payload",
            )

    @app.get("/calls/{call_id}", response_model=CallState)
    def get_call(call_id: str, request: Request) -> CallState:
        call = service.get_call(_engine(request), call_id)
        if call is None:
            raise HTTPException(status_code=404, detail="call not found")
        return call

    @app.get("/calls/{call_id}/events", response_model=list[CallEventOut])
    def get_call_events(call_id: str, request: Request) -> list[CallEventOut]:
        """Every distinct event received for the call, ordered by event timestamp."""
        events = service.list_call_events(_engine(request), call_id)
        if not events:
            raise HTTPException(status_code=404, detail="call not found")
        return events

    @app.get("/health")
    def health(request: Request) -> dict[str, str]:
        with _engine(request).connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
