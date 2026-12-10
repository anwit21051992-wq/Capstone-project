"""
idempotency.py — ``Idempotency-Key`` for state-changing requests (plan task 3.16, edge-case C.2).

    status, body, replayed = await run_idempotent(sessions, scope, key, request_hash, handler)

The first request with a key records it, runs ``handler`` (which returns ``(status, body)``) and stores the
response; a retry with the same key and body gets that response back (``replayed`` true) and the handler is not
called again, so a double click or a retried network call cannot ask a question or approve a reply twice. The
same key with a different body is refused (422), and the same key while the first request is still running is
409. Scope is ``actor + method + path``, so keys never collide across users or endpoints. No key means no
protection and the handler simply runs. If the handler fails unexpectedly the key is released so the retry can
run. Stored bodies hold what the API returned (ids, statuses, redacted draft content), never the raw request.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.core.db import IdempotencyKey

MAX_KEY_CHARS = 128
Handler = Callable[[], Awaitable[tuple[int, dict[str, Any]]]]


class InvalidKey(ValueError):
    pass


def check_key(key: str | None) -> str | None:
    if key is None:
        return None
    key = key.strip()
    if not key or len(key) > MAX_KEY_CHARS or not key.isprintable():
        raise InvalidKey(f"Idempotency-Key must be 1 to {MAX_KEY_CHARS} printable characters")
    return key


async def run_idempotent(
    sessions: Callable[[], Any],
    scope: str,
    key: str | None,
    request_hash: str,
    handler: Handler,
) -> tuple[int, dict[str, Any], bool]:
    """``(status, body, replayed)``. See the module docstring."""
    key = check_key(key)
    if key is None:
        status, body = await handler()
        return status, body, False

    async with sessions() as session:
        session.add(
            IdempotencyKey(
                scope=scope,
                key=key,
                request_hash=request_hash,
                state="started",
                created_at=datetime.now(UTC),
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            row = (
                await session.execute(
                    select(IdempotencyKey).where(
                        IdempotencyKey.scope == scope, IdempotencyKey.key == key
                    )
                )
            ).scalar_one()
            if row.request_hash != request_hash:
                return (
                    422,
                    {
                        "error": "idempotency_key_reuse",
                        "detail": "this key was used with a different request",
                    },
                    False,
                )
            if row.state != "done":
                return (
                    409,
                    {
                        "error": "in_progress",
                        "detail": "the first request with this key is still running",
                    },
                    False,
                )
            return row.response_status or 200, json.loads(row.response_body or "{}"), True

    try:
        status, body = await handler()
    except BaseException:
        async with sessions() as session:  # release the key so a retry can run
            await session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.scope == scope, IdempotencyKey.key == key
                )
            )
            await session.commit()
        raise
    async with sessions() as session:
        row = (
            await session.execute(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == scope, IdempotencyKey.key == key
                )
            )
        ).scalar_one()
        row.state, row.response_status = "done", status
        row.response_body = json.dumps(body, sort_keys=True, default=str)
        await session.commit()
    return status, body, False
