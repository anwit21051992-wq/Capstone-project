"""
api.py — the HTTP surface for operator actions (plan task 2.18, arch §10.4).

Today it holds ``POST /api/pulses/{id}/republish``, ``GET /healthz`` and the response-loop endpoints of
``response_api.py`` (task 3.16); the rest (runs, views) arrives with Phase 4 and 5.

    app = create_app()                       # uvicorn src.interface.api:app
    POST /api/pulses/<id>/republish          Authorization: Bearer <API_TOKEN>
         {"docs_confirmed_absent": false}    optional body

Responses (never the pulse content, only identifiers and statuses):

* **200** the Google steps ran: ``{"pulse_id", "status", "docs", "gmail", "run_id"}``. ``status`` is
  ``published`` or, if a step failed again, ``partially_published``.
* **404** no such pulse. **409** the pulse is already published or is a preview (``not_republishable``),
  another republish is running (``busy``), or the last Docs append may have landed (``docs_uncertain``:
  check the Doc for the pulse marker, then send ``docs_confirmed_absent: true``).
* **401** wrong or missing token. **503** ``API_TOKEN`` is not set: the endpoint fails closed.

Authentication is a deliberate stopgap. The architecture asks for sessions, roles and CSRF (§10.3); until
the Phase 5 user layer exists, one bearer token (``API_TOKEN``) guards the state-changing endpoint, and an
unset token refuses everything. ``require_operator`` is the single dependency to replace. The republish is
idempotent by design, so an ``Idempotency-Key`` header is accepted and changes nothing.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import settings
from src.core.logging import get_logger
from src.core.preflight import check_stores
from src.core.runs import PipelineBusy
from src.interface.email_draft_api import register_email_draft_routes
from src.interface.explainer_api import register_explainer_routes
from src.interface.read_api import register_read_routes
from src.interface.readiness import Readiness, load_embedding_model
from src.interface.response_api import register_response_routes
from src.interface.schedule_api import register_schedule_routes
from src.response_loop.approval import ApprovalGate
from src.response_loop.runtime import QuestionProcessor, build_default_processor
from src.response_loop.signal_trace import DEFAULT_LIMIT, pulse_signals
from src.weekly_loop.gmail_publisher import GmailPublisher
from src.weekly_loop.republish import (
    DocsUncertain,
    NotRepublishable,
    PulseNotFound,
    Republisher,
)

log = get_logger(__name__)


class RepublishBody(BaseModel):
    docs_confirmed_absent: bool = False


def _bearer(authorization: str | None) -> str:
    scheme, _, value = (authorization or "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def create_app(
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    republisher: Republisher | None = None,
    token: str | None = None,
    processor: QuestionProcessor | None = None,
    gate: ApprovalGate | None = None,
    readiness: Readiness | None = None,
    load_model: Callable[[], object] = load_embedding_model,
    gmail: GmailPublisher | None = None,
    preflight: Callable[[], Awaitable[None]] | None = None,
) -> FastAPI:
    """Build the app. Arguments are for tests; the defaults read the real database and settings."""
    ready = readiness or Readiness(required=settings.require_model_ready)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Production refuses to start with an unreachable store (edge 0.3); tests and local runs skip it.
        check = preflight or (check_stores if settings.is_production else None)
        if check is not None:
            await check()
        if (
            settings.reset_reviews_on_start
        ):  # a one-time clean slate; the flag is removed after the deploy
            from src.weekly_loop.review_reset import reset_unpublished_reviews

            async with sessions()() as session:
                await reset_unpublished_reviews(session)
        ready.start(load_model)  # no-op unless the model is required to be ready
        yield

    app = FastAPI(
        title="Groww pulse operator API", docs_url=None, redoc_url=None, lifespan=lifespan
    )
    expected = settings.api_token if token is None else token

    def sessions() -> async_sessionmaker[AsyncSession]:
        if session_factory is not None:
            return session_factory
        from src.core.db import AsyncSessionLocal

        return AsyncSessionLocal

    async def require_operator(authorization: str | None = Header(default=None)) -> str:
        if not expected:
            raise HTTPException(503, detail={"error": "api_not_configured"})
        if not secrets.compare_digest(_bearer(authorization).encode(), expected.encode()):
            raise HTTPException(
                401, detail={"error": "unauthorized"}, headers={"WWW-Authenticate": "Bearer"}
            )
        return "api-token"

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        async with sessions()() as session:
            await session.execute(text("SELECT 1"))
        return JSONResponse(ready.body(), status_code=200 if ready.ok else 503)

    @app.post("/api/pulses/{pulse_id}/republish")
    async def republish(
        pulse_id: str,
        body: RepublishBody | None = None,
        actor: str = Depends(require_operator),
        idempotency_key: str | None = Header(default=None),
    ) -> JSONResponse:
        body = body or RepublishBody()
        publisher = republisher or Republisher()
        try:
            async with sessions()() as session:
                result = await publisher.republish(
                    session,
                    pulse_id,
                    docs_confirmed_absent=body.docs_confirmed_absent,
                    actor=actor,
                )
        except PulseNotFound:
            return JSONResponse({"error": "pulse_not_found"}, status_code=404)
        except NotRepublishable as exc:
            return JSONResponse({"error": exc.code, "status": exc.status}, status_code=409)
        except DocsUncertain as exc:
            return JSONResponse({"error": exc.code, "hint": str(exc)}, status_code=409)
        except PipelineBusy:
            return JSONResponse({"error": "busy"}, status_code=409)
        log.info(
            "api_republish",
            category="api",
            pulse_id=pulse_id,
            status=result.status,
            idempotency_key=bool(idempotency_key),
        )
        return JSONResponse(result.summary())

    @app.get("/api/pulses/{pulse_id}/signals")
    async def pulse_signal_details(
        pulse_id: str,
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=200),
        actor: str = Depends(require_operator),
    ) -> JSONResponse:
        """The support signals of a pulse with the redacted questions behind each (task 4.4; app view only)."""
        async with sessions()() as session:
            details = await pulse_signals(session, pulse_id, limit=limit)
        if details is None:
            return JSONResponse({"error": "pulse_not_found"}, status_code=404)
        return JSONResponse({"pulse_id": pulse_id, "signals": [d.to_dict() for d in details]})

    built: dict[str, QuestionProcessor] = {}

    def get_processor() -> QuestionProcessor:
        """The injected processor, or the real stack built on first use (it loads the embedding model)."""
        if processor is not None:
            return processor
        if "p" not in built:
            built["p"] = build_default_processor(sessions())
        return built["p"]

    register_response_routes(
        app, lambda: sessions()(), require_operator, get_processor, gate
    )  # task 3.16
    register_explainer_routes(app, lambda: sessions()(), require_operator)  # task 4.5
    register_read_routes(app, lambda: sessions()(), require_operator)  # tasks 5.5, 5.6, 5.15
    register_schedule_routes(app, lambda: sessions()(), require_operator)  # task 5.11
    register_email_draft_routes(app, lambda: sessions()(), require_operator, gmail=gmail)
    return app


#: ``uvicorn src.interface.api:app``. Built lazily so importing the module needs no database.
def __getattr__(name: str) -> Any:
    if name == "app":
        return create_app()
    raise AttributeError(name)
