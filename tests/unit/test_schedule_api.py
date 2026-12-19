"""The trigger endpoints and the CI client (task 5.11)."""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.db import PipelineRun
from src.core.runs import finish_run, start_run
from src.interface.api import create_app
from tests.unit.test_workflows import trigger_module

ROOT_CI = Path(__file__).resolve().parents[2] / "scripts" / "ci"
TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def build(db_session, ingest=None, weekly=None):
    from src.interface.schedule_api import register_schedule_routes

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=TOKEN)
    return (
        factory,
        app,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"),
        register_schedule_routes,
    )


async def test_the_endpoints_need_the_operator_token(db_session):
    _, _, c, _ = build(db_session)
    async with c:
        for method, path in (
            ("post", "/api/schedule/ingestion"),
            ("post", "/api/schedule/weekly"),
            ("get", "/api/runs/x"),
        ):
            assert (await getattr(c, method)(path)).status_code == 401


async def test_ingestion_starts_a_run_in_the_background_and_returns_its_id(db_session):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    calls = []

    async def job(trigger, actor):
        calls.append((trigger, actor))
        async with factory() as s:
            run = await start_run(s, "ingestion", trigger, actor)
            await finish_run(s, run, "succeeded", {"pages": 3})

    from fastapi import FastAPI

    from src.interface.schedule_api import register_schedule_routes

    app = FastAPI()

    async def op():
        return "t"

    register_schedule_routes(app, lambda: factory(), op, run_ingestion_job=job)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/schedule/ingestion", json={"trigger": "scheduled"})
        body = r.json()
        assert r.status_code == 202 and body["action"] == "run" and body["run_id"]
        assert calls == [("scheduled", "github-actions")]
        got = await c.get(f"/api/runs/{body['run_id']}")
        assert got.json()["status"] == "succeeded" and got.json()["summary"] == {"pages": 3}
        assert (await c.get("/api/runs/nope")).status_code == 404


async def test_a_second_ingestion_trigger_while_one_runs_is_a_skip_not_a_second_run(db_session):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    async with factory() as s:
        await start_run(s, "ingestion", "scheduled", "x")
    app = create_app(session_factory=factory, token=TOKEN)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/schedule/ingestion", json={}, headers=AUTH)
    assert r.status_code == 200 and r.json() == {
        "action": "skip",
        "reason": "another_run_in_progress",
    }


async def test_weekly_asks_the_gate_and_records_a_missed_week(db_session, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    import src.interface.schedule_api as mod

    # Monday 16:00 IST (10:30 UTC), no run yet: more than 6 hours after 09:00 IST
    class Late:
        def now(self):
            return datetime(2026, 12, 14, 10, 30, tzinfo=UTC)

    monkeypatch.setattr(mod, "system_clock", Late())
    app = create_app(session_factory=factory, token=TOKEN)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/schedule/weekly", json={"event": "schedule", "cron": "30 9 * * 1"}, headers=AUTH
        )
        again = await c.post(
            "/api/schedule/weekly", json={"event": "schedule", "cron": "30 9 * * 1"}, headers=AUTH
        )
    assert r.json()["action"] == "missed"
    from sqlalchemy import select

    async with factory() as s:
        rows = (
            (await s.execute(select(PipelineRun).where(PipelineRun.status == "missed")))
            .scalars()
            .all()
        )
    assert len(rows) == 1 and again.json()["action"] == "skip"  # recorded once, not on every hit


async def test_weekly_runs_the_loop_when_the_gate_says_run(db_session, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    import src.interface.schedule_api as mod

    class OnTime:
        def now(self):
            return datetime(2026, 12, 14, 4, 0, tzinfo=UTC)  # 09:30 IST Monday

    monkeypatch.setattr(mod, "system_clock", OnTime())
    seen = []

    async def job(trigger, actor):
        seen.append(trigger)
        async with factory() as s:
            run = await start_run(s, "weekly_loop", trigger, actor)
            await finish_run(s, run, "succeeded")

    from fastapi import FastAPI

    app = FastAPI()

    async def op():
        return "t"

    mod.register_schedule_routes(app, lambda: factory(), op, run_weekly_job=job)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/schedule/weekly", json={"event": "schedule", "cron": "30 3 * * 1"})
    assert r.status_code == 202 and r.json()["trigger"] == "scheduled"
    assert seen == ["scheduled"]


# ── the CI client ────────────────────────────────────────────────────────────


def fake_http(script):
    """script: list of (method, path-prefix, status, body) answered in order of matching calls."""
    calls = []

    def http(method, path, body):
        calls.append((method, path, body))
        for m, p, code, out in script:
            if m == method and path.startswith(p):
                if isinstance(out, Exception):
                    raise out
                if isinstance(out, list):
                    return code, out.pop(0) if len(out) > 1 else out[0]
                return code, out
        raise AssertionError(f"unexpected call {method} {path}")

    return http, calls


def args(**kw):
    base = dict(
        kind="weekly",
        event="schedule",
        cron="30 3 * * 1",
        dispatch_trigger="",
        trigger="scheduled",
        summary_file=None,
        pulse_id=None,
        docs_confirmed_absent=False,
    )
    base.update(kw)
    return argparse.Namespace(**base)


def drive(a, script):
    t = trigger_module()
    http, calls = fake_http(script)
    clock = iter(range(0, 10_000_000, 20))
    return t.run(a, http, sleep=lambda s: None, clock=lambda: next(clock)), calls


def test_classify_maps_each_final_status_to_an_exit_code():
    t = trigger_module()
    assert t.classify("weekly", "running") is None
    assert [
        t.classify("weekly", s)
        for s in ("succeeded", "blocked", "partially_published", "failed", "abandoned")
    ] == [0, 3, 3, 3, 1]
    assert [
        t.classify("ingestion", s)
        for s in ("succeeded", "succeeded_with_failures", "failed", "abandoned")
    ] == [0, 0, 1, 1]


def test_a_skip_is_a_green_job_and_starts_nothing_to_poll():
    code, calls = drive(
        args(),
        [
            ("GET", "/healthz", 200, {}),
            ("POST", "/api/schedule/weekly", 200, {"action": "skip", "reason": "already_done"}),
        ],
    )
    assert code == 0 and not any(c[1].startswith("/api/runs") for c in calls)


def test_a_missed_week_is_a_red_job():
    code, _ = drive(
        args(),
        [
            ("GET", "/healthz", 200, {}),
            (
                "POST",
                "/api/schedule/weekly",
                200,
                {"action": "missed", "reason": "more_than_6h_late"},
            ),
        ],
    )
    assert code == 1


def test_a_run_is_polled_until_it_finishes_and_its_status_is_the_exit_code():
    script = [
        ("GET", "/healthz", 200, {}),
        (
            "POST",
            "/api/schedule/weekly",
            202,
            {"action": "run", "trigger": "scheduled", "run_id": "r1"},
        ),
        (
            "GET",
            "/api/runs/r1",
            200,
            [
                {"run_id": "r1", "status": "running"},
                {"run_id": "r1", "status": "running"},
                {"run_id": "r1", "status": "partially_published", "summary": {"x": 1}},
            ],
        ),
    ]
    code, calls = drive(args(), script)
    assert code == 3 and sum(1 for c in calls if c[1] == "/api/runs/r1") == 3


def test_a_run_killed_by_a_deploy_is_abandoned_and_red():
    script = [
        ("GET", "/healthz", 200, {}),
        (
            "POST",
            "/api/schedule/ingestion",
            202,
            {"action": "run", "trigger": "scheduled", "run_id": "r"},
        ),
        ("GET", "/api/runs/r", 200, {"run_id": "r", "status": "abandoned"}),
    ]
    code, _ = drive(args(kind="ingestion"), script)
    assert code == 1


def test_a_backend_that_restarts_during_the_poll_is_survived():
    seq = [OSError("down"), OSError("down"), {"run_id": "r", "status": "succeeded"}]
    t = trigger_module()
    state = {"n": 0}

    def http(method, path, body):
        if path == "/healthz":
            return 200, {}
        if method == "POST":
            return 202, {"action": "run", "trigger": "scheduled", "run_id": "r"}
        item = seq[state["n"]]
        state["n"] += 1
        if isinstance(item, Exception):
            raise item
        return 200, item

    clock = iter(range(0, 10_000_000, 20))
    assert t.run(args(), http, sleep=lambda s: None, clock=lambda: next(clock)) == 0


def test_a_backend_that_never_answers_healthz_is_unreachable_and_nothing_is_triggered():
    t = trigger_module()
    calls = []

    def http(method, path, body):
        calls.append(method)
        return 503, {}

    assert t.run(args(), http, sleep=lambda s: None) == 5 and set(calls) == {"GET"}


def test_a_refused_trigger_is_red():
    code, _ = drive(
        args(),
        [
            ("GET", "/healthz", 200, {}),
            ("POST", "/api/schedule/weekly", 401, {"error": "unauthorized"}),
        ],
    )
    assert code == 1


def test_a_run_that_never_ends_hits_the_time_limit():
    script = [
        ("GET", "/healthz", 200, {}),
        ("POST", "/api/schedule/ingestion", 202, {"action": "run", "run_id": "r"}),
        ("GET", "/api/runs/r", 200, {"run_id": "r", "status": "running"}),
    ]
    code, _ = drive(args(kind="ingestion"), script)
    assert code == 4


def test_republish_reports_the_pulse_status():
    ok, _ = drive(
        args(kind="republish", pulse_id="p"),
        [
            ("GET", "/healthz", 200, {}),
            ("POST", "/api/pulses/p/republish", 200, {"status": "published"}),
        ],
    )
    partial, _ = drive(
        args(kind="republish", pulse_id="p"),
        [
            ("GET", "/healthz", 200, {}),
            ("POST", "/api/pulses/p/republish", 200, {"status": "partially_published"}),
        ],
    )
    refused, _ = drive(
        args(kind="republish", pulse_id="p"),
        [
            ("GET", "/healthz", 200, {}),
            ("POST", "/api/pulses/p/republish", 409, {"error": "docs_uncertain"}),
        ],
    )
    assert (ok, partial, refused) == (0, 3, 1)


def test_the_client_is_standard_library_only():
    src = (ROOT_CI / "trigger_and_wait.py").read_text(encoding="utf-8")
    imports = [
        ln.split()[1].split(".")[0]
        for ln in src.splitlines()
        if ln.startswith(("import ", "from "))
    ]
    import sys

    assert all(m in sys.stdlib_module_names or m == "__future__" for m in imports), imports
    assert asyncio  # keep the import used


def test_a_refusal_names_its_reason() -> None:
    trigger = trigger_module()
    assert "api_not_configured" in trigger.refusal_reason(
        503, {"detail": {"error": "api_not_configured"}}
    )
    assert "API_TOKEN secret does not match" in trigger.refusal_reason(
        401, {"detail": {"error": "unauthorized"}}
    )
    assert trigger.refusal_reason(500, {}) == ""
