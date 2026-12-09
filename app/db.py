import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, make_url, text

# No user or password: libpq falls back to your OS user, which is how a
# Homebrew or Postgres.app install is set up by default.
DEFAULT_DATABASE_URL = "postgresql+psycopg://localhost:5432/calls"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Arbitrary constant used as an advisory-lock key so that several app
# processes starting at once don't race each other creating the schema.
_SCHEMA_LOCK_KEY = 815_201


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def make_engine(url: str | None = None) -> Engine:
    # Pin the session timezone so timestamps come back in UTC whatever the
    # server's default is.
    return create_engine(
        url or database_url(),
        pool_pre_ping=True,
        connect_args={"options": "-c timezone=UTC"},
    )


def ensure_database(url: str | None = None) -> None:
    """Create the target database if it doesn't exist yet."""
    target = make_url(url or database_url())
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": target.database}
            ).first()
            if not exists:
                quoted = conn.dialect.identifier_preparer.quote(target.database)
                conn.exec_driver_sql(f"CREATE DATABASE {quoted}")
    finally:
        admin.dispose()


def init_schema(engine: Engine) -> None:
    statements = [s.strip() for s in SCHEMA_PATH.read_text().split(";") if s.strip()]
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
        for stmt in statements:
            conn.exec_driver_sql(stmt)
