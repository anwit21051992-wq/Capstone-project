"""
explainer_api.py — the canonical explainers endpoints (plan task 4.5, arch §10.4).

    GET  /api/explainers                    active canonical explainers (``?include_retired=true`` adds retired ones)
    POST /api/explainers/{id}/retire        the admin action; accepts an ``Idempotency-Key``

Behind the same operator token as the rest of the API. Architecture §10.4 wants ``admin`` for the retire; roles
arrive with task 3.17, so for now the one token is the admin. Each active explainer reports how many current
drafts still wait on it (``pending_drafts``): retiring blocks their approval (task 4.8), so the caller can warn.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Header, Query
from fastapi.responses import JSONResponse

from src.core import canonical_store as store
from src.core.db import FeeExplainer
from src.core.logging import get_logger
from src.interface.idempotency import InvalidKey, check_key, run_idempotent

log = get_logger(__name__)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def explainer_view(row: FeeExplainer, *, pending_drafts: int | None = None) -> dict[str, Any]:
    view: dict[str, Any] = {
        "explainer_id": row.explainer_id,
        "fee_topic": row.fee_topic,
        "content": row.content,
        "source_links": [u for u in (row.source_link_1, row.source_link_2) if u],
        "last_checked": row.last_checked.isoformat(),
        "active": store.is_active(row),
        "published_at": _iso(row.published_at),
        "retired_at": _iso(row.retired_at),
        "offered_count": row.offered_count,
        "reuse_count": row.reuse_count,
    }
    if pending_drafts is not None:
        view["pending_drafts"] = pending_drafts
    return view


def register_explainer_routes(
    app: FastAPI,
    sessions: Callable[[], Any],
    require_operator: Callable[..., Awaitable[str]],
) -> None:
    @app.get("/api/explainers")
    async def list_explainers(
        include_retired: bool = Query(default=False),
        actor: str = Depends(require_operator),
    ) -> JSONResponse:
        async with sessions() as session:
            active = [
                explainer_view(
                    r, pending_drafts=await store.pending_drafts_using(session, r.explainer_id)
                )
                for r in await store.list_active(session)
            ]
            retired = (
                [explainer_view(r) for r in await store.list_retired(session)]
                if include_retired
                else []
            )
        return JSONResponse({"explainers": active, "retired": retired})

    @app.post("/api/explainers/{explainer_id}/retire")
    async def retire_explainer(
        explainer_id: str,
        actor: str = Depends(require_operator),
        idempotency_key: str | None = Header(default=None),
    ) -> JSONResponse:
        try:
            check_key(idempotency_key)
        except InvalidKey as exc:
            return JSONResponse(
                {"error": "invalid_idempotency_key", "detail": str(exc)}, status_code=422
            )

        async def handle() -> tuple[int, dict[str, Any]]:
            async with sessions() as session:
                pending = await store.pending_drafts_using(session, explainer_id)
                try:
                    row = await store.retire(
                        session, explainer_id, now=datetime.now(UTC).replace(tzinfo=None)
                    )
                except store.ExplainerNotFound:
                    return 404, {"error": "explainer_not_found"}
                except store.AlreadyRetired:
                    return 409, {"error": "already_retired"}
                await session.commit()
                log.info(
                    "explainer_retired",
                    category="api",
                    explainer_id=explainer_id,
                    fee_topic=row.fee_topic,
                    actor=actor,
                    pending_drafts=pending,
                )
                return 200, {"explainer": explainer_view(row), "pending_drafts": pending}

        body_hash = hashlib.sha256(json.dumps({"id": explainer_id}).encode()).hexdigest()
        status, body, replayed = await run_idempotent(
            sessions,
            f"{actor} POST /api/explainers/{explainer_id}/retire",
            idempotency_key,
            body_hash,
            handle,
        )
        return JSONResponse(
            body, status_code=status, headers={"Idempotent-Replay": "true"} if replayed else None
        )
