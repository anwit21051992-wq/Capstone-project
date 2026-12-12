"""
email_draft_api.py — ``POST /api/pulses/{id}/email-draft``: create the Gmail draft of a stored pulse on demand.

It creates a draft and nothing else: ``gmail_send_email`` stays blocked in the MCP client, so nobody can send from
here. One draft per pulse: if the pulse already has a draft id, that id is returned and nothing is called.
The Docs step is not touched. A preview is allowed (its subject is marked) so the draft path can be tried before the
first real run; it keeps its ``preview`` status.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.db import FeeExplainer, Pulse, PulseWindow
from src.core.logging import get_logger
from src.mcp_integrations.workspace_mcp import McpNotConfigured
from src.weekly_loop.gmail_publisher import GmailNotConfigured, GmailPublisher
from src.weekly_loop.publishing import window_label
from src.weekly_loop.republish import explainer_text
from src.weekly_loop.validators import ValidationReport

log = get_logger(__name__)

_locks: dict[str, asyncio.Lock] = {}


def _label(pulse: Pulse, window: PulseWindow | None) -> str:
    if window is not None:
        return window_label(window.window_start, window.window_end)
    try:
        import json

        st = json.loads(pulse.structure_json or "{}")
        return window_label(
            datetime.fromisoformat(st["window_start"]), datetime.fromisoformat(st["window_end"])
        )
    except (KeyError, ValueError, TypeError):
        return (pulse.generated_at or datetime.now(UTC).replace(tzinfo=None)).strftime("%d %b %Y")


def register_email_draft_routes(
    app: FastAPI,
    sessions: Callable[[], AsyncSession],
    require_operator: Callable[..., Any],
    *,
    gmail: GmailPublisher | None = None,
) -> None:
    @app.post("/api/pulses/{pulse_id}/email-draft")
    async def email_draft(pulse_id: str, actor: str = Depends(require_operator)) -> JSONResponse:
        lock = _locks.setdefault(pulse_id, asyncio.Lock())
        async with lock, sessions() as session:
            pulse = await session.get(Pulse, pulse_id)
            if pulse is None:
                return JSONResponse({"error": "pulse_not_found"}, status_code=404)
            if pulse.gmail_draft_id:
                return JSONResponse(_body(pulse, created=False))
            window = (
                await session.get(PulseWindow, pulse.pulse_window_id)
                if pulse.pulse_window_id
                else None
            )
            row = (
                await session.execute(select(FeeExplainer).where(FeeExplainer.pulse_id == pulse_id))
            ).scalar_one_or_none()
            label = _label(pulse, window)
            if pulse.status == "preview":
                label = f"Preview, {label}"
            try:
                result = await (gmail or GmailPublisher()).create_draft(
                    pulse_id,
                    label,
                    pulse.content,
                    explainer_text(row) if row is not None else None,
                    report=ValidationReport(),
                )
            except GmailNotConfigured:
                return JSONResponse({"error": "no_recipient"}, status_code=503)
            except McpNotConfigured:
                return JSONResponse({"error": "mcp_not_configured"}, status_code=503)
            if not result.has_draft:
                pulse.gmail_status = "failed"
                await session.commit()
                return JSONResponse(
                    {"error": "draft_failed", "code": result.error_code}, status_code=502
                )
            pulse.gmail_draft_id = result.draft_id
            pulse.gmail_status = result.status
            if pulse.status == "partially_published" and pulse.docs_status in (
                "published",
                "skipped",
            ):
                pulse.status = "published"
                pulse.published_at = datetime.now(UTC).replace(tzinfo=None)
            await session.commit()
            log.info("api_email_draft", category="api", pulse_id=pulse_id, actor=actor)
            return JSONResponse(_body(pulse, created=True))


def _body(pulse: Pulse, *, created: bool) -> dict[str, Any]:
    return {
        "pulse_id": pulse.pulse_id,
        "gmail_status": pulse.gmail_status or "created",
        "gmail_draft_id": pulse.gmail_draft_id,
        "created": created,
        "status": pulse.status,
    }
