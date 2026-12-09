import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import ensure_database, init_schema, make_engine
from app.main import create_app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://localhost:5432/calls_test"
)


@pytest.fixture(scope="session")
def engine():
    ensure_database(TEST_DATABASE_URL)
    engine = make_engine(TEST_DATABASE_URL)
    init_schema(engine)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_db(engine):
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE calls, call_events"))
    yield


@pytest.fixture
def client(engine):
    with TestClient(create_app(engine)) as c:
        yield c
