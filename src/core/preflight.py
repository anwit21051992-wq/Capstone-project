"""
preflight.py — fail fast when a backing store is unreachable at boot (edge-case 0.3).

A wrong ``DATABASE_URL`` or an unusable Chroma directory must stop the app with a message that names
the store and the setting to fix, not hang on the first request or let it run with no data behind it.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.logging import get_logger
from src.core.vector_store import VectorStore

log = get_logger(__name__)


class StoreUnavailable(RuntimeError):  # noqa: N818
    """A required store cannot be reached. ``store`` is ``metadata`` or ``vector``."""

    def __init__(self, store: str, message: str) -> None:
        super().__init__(message)
        self.store = store


async def check_stores(
    engine: AsyncEngine | None = None,
    vectors: VectorStore | None = None,
    timeout_seconds: float = 10.0,
) -> None:
    """Raise ``StoreUnavailable`` unless the metadata store and the vector store both answer in time."""
    if engine is None:
        from src.core.db import engine as default_engine

        engine = default_engine
    if vectors is None:
        from src.core.vector_store import vector_store

        vectors = vector_store

    try:
        async with asyncio.timeout(timeout_seconds), engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - any failure here means "not reachable"
        raise StoreUnavailable(
            "metadata",
            f"metadata store unreachable ({type(exc).__name__}); check DATABASE_URL and that the database is running",
        ) from exc

    try:
        ok = await asyncio.wait_for(asyncio.to_thread(vectors.heartbeat), timeout_seconds)
    except Exception as exc:  # noqa: BLE001
        raise StoreUnavailable(
            "vector",
            f"vector store unreachable ({type(exc).__name__}); check CHROMA_PERSIST_DIR",
        ) from exc
    if not ok:
        raise StoreUnavailable(
            "vector", "vector store unreachable; check CHROMA_PERSIST_DIR is writable"
        )
    log.info("preflight_ok")
