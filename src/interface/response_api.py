"""
response_api.py — the response-loop endpoints (plan task 3.16, arch §10.4).

    POST /api/questions                    submit a question; 202 and processing runs in the background
    GET  /api/questions/{id}               status and the current draft id (for polling)
    GET  /api/queue                        waiting questions with their current draft, P1 first
    GET  /api/drafts/{id}                  the draft, its version lineage and the actions taken
    POST /api/drafts/{id}/approve          {"version": n}                      409 stale or already actioned
    POST /api/drafts/{id}/edit             {"version": n, "text": "...", "draft_type"?}   new version, checks re-run
    POST /api/drafts/{id}/reject           {"version": n, "reason_code"?}
    POST /api/drafts/{id}/refine           {"version": n, "feedback": "..."}   409... 422 after 5 rounds, 501 until 3.11

Every state-changing POST accepts an ``Idempotency-Key`` header: a retry with the same key and body replays the
first response (header ``Idempotent-Replay: true``) and acts once. Errors are ``{"error": code, "detail"?}``
with the gate's status codes. Only redacted text is ever returned or logged. The draft ``{id}`` is a
``draft_id``; acting on a version that is no longer current is a 409. The agent trace in ``GET /api/drafts``
arrives with task 3.14. Authentication is the bearer-token stopgap of task 2.18 until task 3.17.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Header, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.core import canonical_store
from src.core.db import Draft, Question
from src.core.logging import get_logger
from src.interface.idempotency import InvalidKey, check_key, run_idempotent
from src.response_loop.approval import ApprovalGate, GateError
from src.response_loop.intake import IntakeRejected, QuestionIntake
from src.response_loop.runtime import QuestionProcessor
from src.response_loop.store import (
    current_draft,
    draft_history,
    get_question,
    list_actions,
    list_queue,
)

log = get_logger(__name__)

QUEUE_STATUSES = ("drafted", "needs_human", "processing", "pending", "closed")
MAX_QUEUE = 200


class QuestionBody(BaseModel):
    question: str = Field(
        max_length=20_000
    )  # the intake enforces the real limit; this only bounds the parse
    session_id: str | None = Field(default=None, max_length=64)


class ApproveBody(BaseModel):
    version: int = Field(ge=1)


class EditBody(BaseModel):
    version: int = Field(ge=1)
    text: str = Field(max_length=20_000)
    draft_type: str | None = Field(default=None, max_length=32)


class RejectBody(BaseModel):
    version: int = Field(ge=1)
    reason_code: str = Field(default="other", max_length=32)


class RefineBody(BaseModel):
    version: int = Field(ge=1)
    feedback: str = Field(max_length=2_000)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _split(value: str | None) -> list[str]:
    return [v for v in (value or "").split(",") if v]


def draft_view(d: Draft) -> dict[str, Any]:
    return {
        "draft_id": d.draft_id,
        "question_id": d.question_id,
        "version": d.version,
        "parent_draft_id": d.parent_draft_id,
        "origin": d.origin,
        "is_current": d.is_current,
        "draft_type": d.draft_type,
        "reply_text": d.reply_text,
        "citation_url": d.citation_url,
        "last_checked": _iso(d.last_checked),
        "citation_snapshot": json.loads(d.citation_snapshot) if d.citation_snapshot else None,
        "routing": {
            "team": d.routing_team,
            "priority": d.routing_priority,
            "note": d.routing_reason,
        },
        "facts_status": d.facts_status,
        "pattern_classification": d.pattern_classification,
        "composer_source": d.composer_source,
        "reviewer_status": d.reviewer_status,
        "reviewer_flags": _split(d.reviewer_flags),
        "incomplete_checks": _split(d.incomplete_checks),
        "rework_count": d.rework_count,
        "refinement_round": d.refinement_round,
        "approval_status": d.approval_status,
        "approved_by": d.approved_by,
        "approved_at": _iso(d.approved_at),
        "approved_text_hash": d.approved_text_hash,
        "created_at": _iso(d.created_at),
        "canonical_explainer_id": d.canonical_explainer_id,
    }


def _hash(body: BaseModel | dict[str, Any]) -> str:
    data = body.model_dump() if isinstance(body, BaseModel) else body
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _error(status: int, code: str, detail: str | None = None) -> tuple[int, dict[str, Any]]:
    return status, {"error": code, **({"detail": detail} if detail else {})}


def register_response_routes(
    app: FastAPI,
    sessions: Callable[[], Any],
    require_operator: Callable[..., Awaitable[str]],
    processor: Callable[[], QuestionProcessor],
    gate: ApprovalGate | None = None,
) -> None:
    """Add the response-loop endpoints to *app*. ``processor`` is called when a question needs processing."""
    approval = gate or ApprovalGate()
    tasks: set[asyncio.Task[None]] = set()
    app.state.response_tasks = tasks

    async def wait_idle() -> None:
        """Wait for background processing to finish (tests, and a clean shutdown)."""
        while tasks:
            await asyncio.gather(*list(tasks), return_exceptions=True)

    app.state.wait_idle = wait_idle

    def respond(status: int, body: dict[str, Any], replayed: bool = False) -> JSONResponse:
        return JSONResponse(
            body, status_code=status, headers={"Idempotent-Replay": "true"} if replayed else None
        )

    async def idempotent(
        actor: str, request_path: str, key: str | None, body_hash: str,
        handler: Callable[[], Awaitable[tuple[int, dict[str, Any]]]],
    ) -> JSONResponse:  # fmt: skip
        try:
            check_key(key)
        except InvalidKey as exc:
            return respond(*_error(422, "invalid_idempotency_key", str(exc)))
        status, body, replayed = await run_idempotent(
            sessions, f"{actor} POST {request_path}", key, body_hash, handler
        )
        return respond(status, body, replayed)

    # ── Questions ──────────────────────────────────────────────────────────────

    @app.post("/api/questions", status_code=202)
    async def submit_question(
        body: QuestionBody,
        actor: str = Depends(require_operator),
        idempotency_key: str | None = Header(default=None),
    ) -> JSONResponse:
        async def handle() -> tuple[int, dict[str, Any]]:
            try:
                async with sessions() as session:
                    accepted = await QuestionIntake().accept(
                        session, body.question, session_id=body.session_id
                    )
            except IntakeRejected as rejected:
                return _error(422, rejected.code, rejected.message)  # never echoes the input
            task = asyncio.create_task(
                processor().run(accepted), name=f"question:{accepted.question_id}"
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            return 202, {
                "question_id": accepted.question_id,
                "status": "pending",
                "pii_redaction_count": accepted.pii_redaction_count,
            }

        return await idempotent(actor, "/api/questions", idempotency_key, _hash(body), handle)

    @app.get("/api/questions/{question_id}")
    async def question_status(
        question_id: str, actor: str = Depends(require_operator)
    ) -> JSONResponse:
        async with sessions() as session:
            question = await get_question(session, question_id)
            if question is None:
                return respond(*_error(404, "question_not_found"))
            draft = await current_draft(session, question_id)
            return respond(200, {
                "question_id": question_id,
                "status": question.status,
                "cluster_key": question.cluster_key,
                "compliance_flags": _split(question.compliance_flags),
                "current_draft_id": draft.draft_id if draft else None,
                "current_version": draft.version if draft else None,
            })  # fmt: skip

    @app.get("/api/queue")
    async def queue(
        status: str | None = Query(default=None, description="comma-separated question statuses"),
        limit: int = Query(default=50, ge=1, le=MAX_QUEUE),
        actor: str = Depends(require_operator),
    ) -> JSONResponse:
        wanted = tuple(
            s for s in ("drafted,needs_human" if status is None else status).split(",") if s
        )
        if not wanted or any(s not in QUEUE_STATUSES for s in wanted):
            return respond(
                *_error(422, "invalid_status", f"status must be among {', '.join(QUEUE_STATUSES)}")
            )
        async with sessions() as session:
            items = await list_queue(session, wanted, limit=limit)
        return respond(200, {"count": len(items), "items": [_queue_item(i) for i in items]})

    # ── Drafts ─────────────────────────────────────────────────────────────────

    @app.get("/api/drafts/{draft_id}")
    async def get_draft(draft_id: str, actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            draft = await session.get(Draft, draft_id)
            if draft is None:
                return respond(*_error(404, "draft_not_found"))
            question = await session.get(Question, draft.question_id)
            history = await draft_history(session, draft.question_id)
            actions = await list_actions(session, draft.question_id)
            canonical = None
            if draft.canonical_explainer_id:
                row = await canonical_store.get(session, draft.canonical_explainer_id)
                canonical = {
                    "explainer_id": draft.canonical_explainer_id,
                    "fee_topic": row.fee_topic if row else None,
                    "active": bool(row and canonical_store.is_active(row)),
                    "can_be_approved": bool(row and canonical_store.is_active(row)),
                }
            return respond(200, {
                "draft": draft_view(draft),
                "canonical": canonical,
                "question": {
                    "question_id": question.question_id,
                    "text": question.text_redacted,
                    "status": question.status,
                    "cluster_key": question.cluster_key,
                    "compliance_flags": _split(question.compliance_flags),
                    "pii_redaction_count": question.pii_redaction_count,
                    "received_at": _iso(question.received_at),
                },
                "lineage": [
                    {
                        "draft_id": h.draft_id, "version": h.version, "origin": h.origin,
                        "is_current": h.is_current, "approval_status": h.approval_status,
                        "reviewer_status": h.reviewer_status, "created_at": _iso(h.created_at),
                    }
                    for h in history
                ],
                "actions": [
                    {
                        "action": a.action, "actor": a.actor, "detail": a.detail, "round": a.round,
                        "draft_id": a.draft_id, "acted_at": _iso(a.acted_at),
                    }
                    for a in actions
                ],
            })  # fmt: skip

    def draft_action(
        verb: str, body_type: type[BaseModel], call: Callable[..., Awaitable[Any]]
    ) -> None:
        async def act(
            draft_id: str,
            body: body_type,  # type: ignore[valid-type]
            actor: str = Depends(require_operator),
            idempotency_key: str | None = Header(default=None),
        ) -> JSONResponse:
            async def handle() -> tuple[int, dict[str, Any]]:
                async with sessions() as session:
                    draft = await session.get(Draft, draft_id)
                    if draft is None:
                        return _error(404, "draft_not_found")
                    if not draft.is_current:
                        return _error(
                            409, "stale_version", "this draft has been replaced by a newer version"
                        )
                    try:
                        result = await call(approval, session, draft.question_id, actor, body)
                    except GateError as exc:
                        return _error(exc.status_code, exc.code, exc.detail)
                    return 200, {
                        "action": result.action,
                        "draft": draft_view(result.draft),
                        "failures": list(result.failures),
                    }

            return await idempotent(
                actor, f"/api/drafts/{draft_id}/{verb}", idempotency_key, _hash(body), handle
            )

        # ``from __future__ import annotations`` makes annotations strings, which cannot name this local type
        act.__annotations__["body"] = body_type
        app.post(f"/api/drafts/{{draft_id}}/{verb}", name=verb)(act)

    draft_action(
        "approve", ApproveBody, lambda g, s, q, a, b: g.approve(s, q, version=b.version, actor=a)
    )
    draft_action(
        "edit", EditBody,
        lambda g, s, q, a, b: g.edit(s, q, version=b.version, actor=a, text=b.text, draft_type=b.draft_type),
    )  # fmt: skip
    draft_action(
        "reject", RejectBody,
        lambda g, s, q, a, b: g.reject(s, q, version=b.version, actor=a, reason_code=b.reason_code),
    )  # fmt: skip
    draft_action(
        "refine", RefineBody,
        lambda g, s, q, a, b: g.refine(s, q, version=b.version, actor=a, feedback=b.feedback),
    )  # fmt: skip


def _queue_item(i: Any) -> dict[str, Any]:
    return {
        "question_id": i.question_id,
        "text": i.text,
        "status": i.status,
        "received_at": _iso(i.received_at),
        "session_id": i.session_id,
        "cluster_key": i.cluster_key,
        "compliance_flags": list(i.compliance_flags),
        "draft_id": i.draft_id,
        "version": i.version,
        "draft_type": i.draft_type,
        "priority": i.priority,
        "team": i.team,
        "reviewer_status": i.reviewer_status,
        "incomplete_checks": list(i.incomplete_checks),
        "approval_status": i.approval_status,
        "canonical_explainer_id": i.canonical_explainer_id,
        "canonical_active": i.canonical_active,
    }
