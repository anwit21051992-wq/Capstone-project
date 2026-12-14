#!/bin/sh
# Start the backend (the Railway start command, or locally): create the data directories, bring the database schema up to date,
# then serve. One worker only: SQLite and the in-process pipeline lock assume a single instance (arch §11.4).
set -eu

case "${DATABASE_URL:-}" in
  sqlite*:///*) mkdir -p "$(dirname "${DATABASE_URL#*:///}")" ;;
esac
# In production these live on the persistent volume (/data); a fresh volume has none of them.
[ -z "${CHROMA_PERSIST_DIR:-}" ] || mkdir -p "$CHROMA_PERSIST_DIR"
[ -z "${LLM_USAGE_FILE:-}" ] || mkdir -p "$(dirname "$LLM_USAGE_FILE")"
python -m alembic upgrade head

exec python -m uvicorn src.interface.api:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
