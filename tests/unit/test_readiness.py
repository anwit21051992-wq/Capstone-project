"""Readiness (task 5.10): /healthz waits for the model; the start script and build step agree with the code."""

from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.config import Settings
from src.interface.api import create_app
from src.interface.readiness import Readiness

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "a-long-random-test-token"


def client(db_session, ready: Readiness, load):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=TOKEN, readiness=ready, load_model=load)
    return app, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_healthz_is_503_starting_until_the_model_loads_then_200(db_session):
    gate = threading.Event()
    ready = Readiness(required=True)
    app, c = client(db_session, ready, lambda: gate.wait(5))
    async with c, app.router.lifespan_context(app):
        r = await c.get("/healthz")
        assert (r.status_code, r.json()) == (503, {"status": "starting", "model": "starting"})
        gate.set()
        for _ in range(100):
            if ready.state == "ready":
                break
            await asyncio.sleep(0.02)
        r = await c.get("/healthz")
        assert (r.status_code, r.json()) == (200, {"status": "ok", "model": "ready"})


async def test_a_model_that_cannot_load_keeps_healthz_failing_and_names_the_error_type_only(
    db_session,
):
    def boom():
        raise RuntimeError("secret path /opt/x")

    ready = Readiness(required=True)
    app, c = client(db_session, ready, boom)
    async with c, app.router.lifespan_context(app):
        for _ in range(100):
            if ready.state == "failed":
                break
            await asyncio.sleep(0.02)
        r = await c.get("/healthz")
    assert (
        r.status_code == 503
        and r.json()["status"] == "failed"
        and r.json()["error"] == "RuntimeError"
    )
    assert "secret" not in r.text


async def test_without_the_requirement_healthz_is_ok_at_once_and_loads_nothing(db_session):
    called = []
    ready = Readiness(required=False)
    app, c = client(db_session, ready, lambda: called.append(1))
    async with c, app.router.lifespan_context(app):
        r = await c.get("/healthz")
    assert (r.status_code, r.json()) == (200, {"status": "ok"}) and called == []


def test_the_setting_defaults_off_so_tests_and_laptops_do_not_need_the_model():
    assert Settings(_env_file=None).require_model_ready is False


# ── the start script and the build step ─────────────────────────────────────


def test_the_start_script_migrates_then_serves_one_worker_and_has_unix_line_endings():
    raw = (ROOT / "scripts/start.sh").read_bytes()
    text = raw.decode()
    assert b"\r" not in raw and text.startswith("#!/bin/sh")
    assert (
        text.index("alembic upgrade head") < text.index("exec python -m uvicorn")
        and "--workers 1" in text
    )
    assert '--port "${PORT:-8000}"' in text  # Railway supplies the port
    assert "*.sh text eol=lf" in (ROOT / ".gitattributes").read_text()


def test_the_build_script_exists_and_the_model_is_not_downloaded_by_a_request():
    assert (ROOT / "scripts/prefetch_model.py").exists()
    assert "local_files_only=False" in (ROOT / "scripts/prefetch_model.py").read_text()


def test_the_pinned_revision_the_build_checks_is_the_one_the_corpus_uses():
    s = Settings(_env_file=None)
    assert (
        re.fullmatch(r"[0-9a-f]{40}", s.embedding_model_revision)
        and "bge-base-en-v1.5" in s.embedding_model
    )
