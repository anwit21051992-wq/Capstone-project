"""
readiness.py — "ready" means the embedding model is loaded (plan task 5.10, arch §11.4).

The BGE model is about 440 MB and takes seconds to load. On a host such as Railway the health check decides when
traffic may arrive, so ``/healthz`` must not say "ok" while the first question would still wait for the model (or
fail to get it). With ``REQUIRE_MODEL_READY`` on, the app starts loading the model in the background at startup and
``/healthz`` answers 503 ``starting`` until it is loaded, then 200. With it off (tests, local development) the
check is just "the database answers", as before.

A model that cannot load (missing files, a revision that does not match the pin) is reported as ``failed`` with
the reason's type, never silently retried: the host should see a failing health check and the deploy log says why.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from src.core.logging import get_logger

log = get_logger(__name__)

State = Literal["disabled", "starting", "ready", "failed"]


@dataclass
class Readiness:
    required: bool = False
    state: State = "disabled"
    error: str | None = None
    _task: asyncio.Task[None] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.state = "starting" if self.required else "disabled"

    @property
    def ok(self) -> bool:
        return self.state in ("disabled", "ready")

    def start(self, load: Callable[[], object]) -> None:
        """Begin loading in a worker thread (the load is blocking CPU and disk work)."""
        if not self.required or self._task is not None:
            return

        async def run() -> None:
            try:
                await asyncio.to_thread(load)
                self.state = "ready"
                log.info("model_ready", category="interface")
            except Exception as exc:  # noqa: BLE001 - the health check reports it; the log carries the type
                self.state, self.error = "failed", type(exc).__name__
                log.error("model_load_failed", category="interface", error=type(exc).__name__)

        self._task = asyncio.create_task(run())

    def body(self) -> dict[str, str]:
        out = {"status": "ok" if self.ok else self.state}
        if self.required:
            out["model"] = self.state
        if self.error:
            out["error"] = self.error
        return out


def load_embedding_model() -> None:
    """Load the process-wide embedder now (the same instance the Facts Agent and the ingestion use)."""
    from src.core.embedder import get_embedder

    get_embedder().embed_query("warm up")
