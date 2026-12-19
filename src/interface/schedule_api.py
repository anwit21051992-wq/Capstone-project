"""
schedule_api.py — the trigger endpoints the GitHub Actions cron calls (plan task 5.11, arch §11.5).

    POST /api/schedule/ingestion   {"trigger": "scheduled" | "manual"}
    POST /api/schedule/weekly      {"event": "schedule" | "workflow_dispatch", "cron": "...", "dispatch_trigger": "manual" | "catch_up"}
    GET  /api/runs/{run_id}        one run, for the workflow to poll

GitHub Actions only keeps time and an alarm: the pipelines run HERE, on the database the response loop also
writes, so the weekly pulse sees the support signals of the week. The weekly endpoint asks the same gate as
before (``schedule_gate.decide``) and answers ``run`` (202, started in the background), ``skip`` (200) or
``missed`` (200, the missed run and its alert are recorded here). The run holds the ``PIPELINE_RUN`` lock on
this host, so a second trigger while one runs is ``skip`` / 409, never a second run. A deploy during a run
kills it; the lock goes stale after two hours and the next cron hit's catch-up reruns the week.

All sit behind the operator token. Responses carry ids, statuses and counts only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select

from src.core.clock import system_clock
from src.core.db import PipelineRun
from src.core.logging import get_logger
from src.core.runs import PipelineBusy, abandon_stale_runs, is_running, record_missed
from src.interface.read_api import run_view
from src.weekly_loop.schedule_gate import decide

log = get_logger(__name__)

#: How long a trigger waits for the background run to write its row, so the caller gets a run id to poll.
ROW_WAIT_SECONDS = 5.0


class IngestionBody(BaseModel):
    trigger: Literal["scheduled", "manual"] = "scheduled"


class WeeklyBody(BaseModel):
    event: Literal["schedule", "workflow_dispatch"] = "schedule"
    cron: str | None = None
    dispatch_trigger: Literal["manual", "catch_up"] | None = None


async def _default_ingestion(sessions: Callable[[], Any], trigger: str, actor: str) -> None:
    from src.core.embedder import get_embedder
    from src.core.registry import SourceRegistry
    from src.core.vector_store import vector_store
    from src.ingestion.fetcher import PageFetcher
    from src.ingestion.pipeline import run_ingestion

    async with PageFetcher() as fetcher, sessions() as session:
        await run_ingestion(
            session,
            registry=SourceRegistry(),
            fetcher=fetcher,
            embedder=get_embedder(),
            store=vector_store,
            trigger=trigger,  # type: ignore[arg-type]
            actor=actor,
        )


async def _default_weekly(sessions: Callable[[], Any], trigger: str, actor: str) -> None:
    from src.weekly_loop.weekly_pipeline import WeeklyPipeline

    async with sessions() as session:
        await WeeklyPipeline().run(session, trigger=trigger, actor=actor)  # type: ignore[arg-type]


def register_schedule_routes(
    app: FastAPI,
    sessions: Callable[[], Any],
    require_operator: Callable[..., Awaitable[str]],
    *,
    run_ingestion_job: Callable[[str, str], Awaitable[None]] | None = None,
    run_weekly_job: Callable[[str, str], Awaitable[None]] | None = None,
) -> None:
    background: set[asyncio.Task[None]] = set()
    ingest = run_ingestion_job or (lambda t, a: _default_ingestion(sessions, t, a))
    weekly = run_weekly_job or (lambda t, a: _default_weekly(sessions, t, a))

    def spawn(
        name: str, job: Callable[[str, str], Awaitable[None]], trigger: str, actor: str
    ) -> None:
        async def guarded() -> None:
            try:
                await job(trigger, actor)
            except PipelineBusy:
                pass  # lost a race with another trigger: the other run is the one that counts
            except Exception as exc:  # noqa: BLE001 - the run row and an alert carry the failure
                log.error(
                    "scheduled_run_failed",
                    category="interface",
                    pipeline=name,
                    error=type(exc).__name__,
                )

        task = asyncio.create_task(guarded())
        background.add(task)
        task.add_done_callback(background.discard)

    async def newest_run_since(pipeline: str, since: datetime) -> PipelineRun | None:
        deadline = asyncio.get_running_loop().time() + ROW_WAIT_SECONDS
        while True:
            async with sessions() as session:
                row = (
                    await session.execute(
                        select(PipelineRun)
                        .where(PipelineRun.pipeline == pipeline, PipelineRun.started_at >= since)
                        .order_by(PipelineRun.started_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
            if row is not None or asyncio.get_running_loop().time() >= deadline:
                return row
            await asyncio.sleep(0.1)

    @app.post("/api/schedule/ingestion")
    async def schedule_ingestion(
        body: IngestionBody | None = None, actor: str = Depends(require_operator)
    ) -> JSONResponse:
        body = body or IngestionBody()
        async with sessions() as session:
            await abandon_stale_runs(session, "ingestion", system_clock.now())
            if await is_running(session, "ingestion"):
                return JSONResponse({"action": "skip", "reason": "another_run_in_progress"})
        started = system_clock.now()
        spawn("ingestion", ingest, body.trigger, "github-actions")
        row = await newest_run_since("ingestion", started)
        return JSONResponse(
            {"action": "run", "trigger": body.trigger, "run_id": row.run_id if row else None},
            status_code=202,
        )

    @app.post("/api/schedule/weekly")
    async def schedule_weekly(
        body: WeeklyBody | None = None, actor: str = Depends(require_operator)
    ) -> JSONResponse:
        body = body or WeeklyBody()
        now = system_clock.now()
        async with sessions() as session:
            decision = await decide(
                session,
                now,
                event=body.event,
                cron=body.cron,
                dispatch_trigger=body.dispatch_trigger,
            )
            if decision.action == "missed":
                await record_missed(session, "weekly_loop", decision.reference, system_clock)
        out: dict[str, Any] = {
            "action": decision.action,
            "reason": decision.reason,
            "week": decision.reference.isoformat(),
        }
        if decision.action != "run":
            return JSONResponse(out)
        spawn("weekly_loop", weekly, decision.trigger or "scheduled", "github-actions")
        row = await newest_run_since("weekly_loop", now)
        out.update(trigger=decision.trigger, run_id=row.run_id if row else None)
        return JSONResponse(out, status_code=202)

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, actor: str = Depends(require_operator)) -> JSONResponse:
        async with sessions() as session:
            row = await session.get(PipelineRun, run_id)
        if row is None:
            return JSONResponse({"error": "run_not_found"}, status_code=404)
        return JSONResponse(run_view(row))
