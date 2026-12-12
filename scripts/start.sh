#!/bin/sh
# Start the backend (Render start command, or locally): bring the database schema up to date, then serve. One worker only: SQLite and the
# in-process pipeline lock assume a single instance (arch §11.4).
set -eu

case "${DATABASE_URL:-}" in
  sqlite*:///*) mkdir -p "$(dirname "${DATABASE_URL#*:///}")" ;;
esac
python -m alembic upgrade head

exec python -m uvicorn src.interface.api:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
