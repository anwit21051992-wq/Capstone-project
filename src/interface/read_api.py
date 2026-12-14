"""
read_api.py — the read endpoints the Phase 5 interface needs (plan tasks 5.5, 5.6 and 5.15, arch §10.4).

    GET  /api/pulses                 the stored pulses, newest first (id, status, word count, doc and mail status)
    GET  /api/pulses/{id}            one pulse: content, trend report and ``structure`` (themes, quotes, signals)
    GET  /api/reviews?ids=a,b        the redacted reviews behind a count (at most 50), for click-through
    POST /api/pulses/preview         start a manual preview run in the background (202; 409 when one is running)
    GET  /api/runs                   the latest pipeline runs with their summaries (the run log)
    GET  /api/sources                the source registry with each page's last-checked date and freshness
    GET  /api/signals                the open support signals (not yet in a published pulse) with their questions
    GET  /api/alerts                 unacknowledged alerts (``?include_acknowledged=true`` for all)
    POST /api/alerts/{id}/ack        acknowledge one alert

All sit behind the operator token. A preview claims no review and publishes nothing, so any signed-in person
may start one; a real weekly run stays with the scheduler. Only counts, ids, statuses and the stored pulse text
are returned: never a review's author, a question's text or a model prompt.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from src.core.config import settings
from src.core.db import Alert, CorpusChunk, PipelineRun, Pulse, Review
from src.core.logging import get_logger
from src.core.registry import SourceRegistry
from src.core.runs import PipelineBusy, is_running
from src.core.taxonomy import taxonomy
from src.response_loop.signal_trace import open_signal_details

log = get_logger(__name__)
MAX_LIMIT = 100
MAX_REVIEW_IDS = 50
#: A source is stale when its page was last fetched more than this many days ago (ingestion runs weekly,
#: so a week plus a day of grace is the corpus rule of arch §11.3).
SOURCE_STALE_DAYS = 8


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _json(text: str | None) -> Any:
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _real_doc_id(value: str) -> str | None:
    """The Google Doc id, or None when it is empty or still the ``.env.example`` placeholder."""
    value = (value or "").strip()
    return value if re.fullmatch(r"[A-Za-z0-9_-]{25,}", value) and "your_" not in value else None


def pulse_summary(p: Pulse) -> dict[str, Any]:
    structure = _json(p.structure_json) or {}
    return {
        "window_start": structure.get("window_start"),
        "window_end": structure.get("window_end"),
        "pulse_id": p.pulse_id,
        "status": p.status,
        "taxonomy_version": p.taxonomy_version,
        "word_count": p.word_count,
        "doc_url": p.doc_url,
        "docs_status": p.docs_status,
        "gmail_status": p.gmail_status,
        "generated_at": _iso(p.generated_at),
        "published_at": _iso(p.published_at),
    }


def run_view(r: PipelineRun) -> dict[str, Any]:
    return {
        "run_id": r.run_id,
        "pipeline": r.pipeline,
        "trigger": r.trigger,
        "status": r.status,
        "started_at": _iso(r.started_at),
        "finished_at": _iso(r.finished_at),
        "summary": _json(r.summary),
    }


def alert_view(a: Alert) -> dict[str, Any]:
    return {
        "alert_id": a.alert_id,
        "run_id": a.run_id,
        "severity": a.severity,
        "code": a.code,
        "message": a.message,
        "raised_at": _iso(a.raised_at),
        "acknowledged_at": _iso(a.acknowledged_at),
    }


def register_read_routes(
    app: FastAPI,
    sessions: Callable[[], Any],
    require_operator: Callable[..., Awaitable[str]],
    *,
    registry: SourceRegistry | None = None,
    start_preview: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    sources = registry or SourceRegistry()
    background: set[asyncio.Task[None]] = (
        set()
    )  # keeps a reference so a running preview is not collected

    async def _default_preview(actor: str) -> None:
        from src.weekly_loop.weekly_pipeline import WeeklyPipeline

        try:
            async with sessions() as session:
                await WeeklyPipeline().run(session, trigger="manual", actor=actor)  # type: ignore[arg-type]
        except PipelineBusy:
            pass
        except Exception as exc:  # noqa: BLE001 - the run log and an alert carry the failure
            log.error("preview_run_failed", category="interface", error=type(exc).__name__)

    runner = start_preview or _default_preview

    @app.get("/api/pulses")
    async def list_pulses(
        limit: int = Query(default=20, ge=1, le=MAX_LIMIT), actor: str = Depends(require_operator)
    ) -> JSONResponse:
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(Pulse).order_by(Pulse.generated_at.desc()).limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        target = _real_doc_id(settings.google_docs_document_id)
        return JSONResponse(
            {
                "count": len(rows),
                "items": [pulse_summary(p) for p in rows],
                # the Google Doc every published pulse is appended to, so the page can link it before a pulse is published
                "target_doc_url": f"https://docs.google.com/document/d/{target}/edit"
                if target
                else None,
            }
        )

    @app.get("/api/pulses/{pulse_id}")
    async def get_pulse(pulse_id: str, actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            pulse = await session.get(Pulse, pulse_id)
            if pulse is None:
                return JSONResponse({"error": "pulse_not_found"}, status_code=404)
            return JSONResponse(
                {
                    **pulse_summary(pulse),
                    "content": pulse.content,
                    "trend": _json(pulse.trend_json),
                    "structure": _json(pulse.structure_json),
                }
            )

    @app.get("/api/reviews")
    async def get_reviews(
        ids: str = Query(default="", description="comma-separated synthetic review ids"),
        actor: str = Depends(require_operator),
    ) -> JSONResponse:
        wanted = [i for i in dict.fromkeys(ids.split(",")) if i.strip()][:MAX_REVIEW_IDS]
        if not wanted:
            return JSONResponse({"error": "ids_required"}, status_code=422)
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(Review).where(Review.synthetic_review_id.in_(wanted))
                    )
                )
                .scalars()
                .all()
            )
        by_id = {r.synthetic_review_id: r for r in rows}
        items = [
            {
                "review_id": i,
                "rating": by_id[i].rating,
                "review_date": by_id[i].review_date.isoformat(),
                "text": by_id[i].text_redacted,
            }
            for i in wanted
            if i in by_id
        ]
        return JSONResponse({"count": len(items), "items": items})

    @app.post("/api/pulses/preview", status_code=202)
    async def preview(actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            if await is_running(session, "weekly_loop"):
                return JSONResponse({"error": "run_in_progress"}, status_code=409)
        task = asyncio.create_task(runner(actor))
        background.add(task)
        task.add_done_callback(background.discard)
        return JSONResponse({"status": "started", "trigger": "manual"}, status_code=202)

    @app.get("/api/runs")
    async def list_runs(
        limit: int = Query(default=20, ge=1, le=MAX_LIMIT),
        pipeline: str | None = Query(default=None),
        actor: str = Depends(require_operator),
    ) -> JSONResponse:
        stmt = select(PipelineRun).order_by(PipelineRun.started_at.desc()).limit(limit)
        if pipeline:
            stmt = stmt.where(PipelineRun.pipeline == pipeline)
        async with sessions() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return JSONResponse({"count": len(rows), "items": [run_view(r) for r in rows]})

    @app.get("/api/sources")
    async def list_sources(actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            fetched = dict(
                (
                    await session.execute(
                        select(CorpusChunk.source_url, func.max(CorpusChunk.fetched_on)).group_by(
                            CorpusChunk.source_url
                        )
                    )
                ).all()
            )
        today = datetime.now(UTC).date()
        items = []
        for s in sources.all_schemes():
            last = fetched.get(s.source_url)
            age = (today - last).days if last else None
            items.append(
                {
                    "scheme_id": s.scheme_id,
                    "name": s.scheme_name,
                    "url": s.source_url,
                    "document_type": s.document_type,
                    "domain": s.domain,
                    "active": s.active,
                    "topics": list(s.topics),
                    "expected_absent": list(s.expected_absent),
                    # None when the page has never been ingested: said so, not shown as fresh.
                    "last_checked": last.isoformat() if last else None,
                    "age_days": age,
                    "freshness": "unknown"
                    if age is None
                    else "stale"
                    if age > SOURCE_STALE_DAYS
                    else "fresh",
                }
            )
        return JSONResponse(
            {"count": len(items), "stale_after_days": SOURCE_STALE_DAYS, "items": items}
        )

    @app.get("/api/signals")
    async def list_open_signals(
        limit: int = Query(default=10, ge=1, le=50), actor: str = Depends(require_operator)
    ) -> JSONResponse:
        async with sessions() as session:
            details = await open_signal_details(session, taxonomy.version, limit=limit)
        return JSONResponse(
            {
                "count": len(details),
                "taxonomy_version": taxonomy.version,
                "signals": [d.to_dict() for d in details],
            }
        )

    @app.get("/api/alerts")
    async def list_alerts(
        include_acknowledged: bool = Query(default=False), actor: str = Depends(require_operator)
    ) -> JSONResponse:
        stmt = select(Alert).order_by(Alert.raised_at.desc()).limit(MAX_LIMIT)
        if not include_acknowledged:
            stmt = stmt.where(Alert.acknowledged_at.is_(None))
        async with sessions() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return JSONResponse({"count": len(rows), "items": [alert_view(a) for a in rows]})

    @app.post("/api/alerts/{alert_id}/ack")
    async def ack_alert(alert_id: str, actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            alert = await session.get(Alert, alert_id)
            if alert is None:
                return JSONResponse({"error": "alert_not_found"}, status_code=404)
            if alert.acknowledged_at is None:
                alert.acknowledged_at = datetime.now(UTC)
                await session.commit()
            return JSONResponse(alert_view(alert))
