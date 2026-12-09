#!/usr/bin/env bash
# One command to run the service locally: creates a virtualenv, installs
# dependencies, creates the database if needed and starts the API on :8000.
# Requires Python 3.10+ and a running PostgreSQL (see README).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet -r requirements.txt

exec .venv/bin/python -m app
