"""Start the service: `python -m app` (or ./start.sh, which also installs dependencies)."""

import os

import uvicorn

from .db import ensure_database

if __name__ == "__main__":
    ensure_database()
    uvicorn.run(
        "app.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
