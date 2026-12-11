"""Read endpoints for the interface (tasks 5.5, 5.6, 5.15): pulses, runs, sources, alerts, the preview start."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.db import Alert, PipelineRun, Pulse
from src.interface.api import create_app

TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def client(db_session, **kw):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=TOKEN, **kw)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def add_pulse(session, status="published", content="Top themes"):
    row = Pulse(
        status=status,
        content=content,
        word_count=2,
        taxonomy_version=2,
        trend_json='{"baseline": true}',
    )
    session.add(row)
    await session.commit()
    return row


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/pulses"), ("GET", "/api/pulses/x"), ("POST", "/api/pulses/preview"),
        ("GET", "/api/runs"), ("GET", "/api/sources"), ("GET", "/api/reviews"), ("GET", "/api/alerts"), ("POST", "/api/alerts/x/ack"),
    ],
)  # fmt: skip
async def test_every_read_route_needs_the_token(db_session, method, path):
    async with client(db_session) as c:
        assert (await c.request(method, path)).status_code == 401


async def test_pulses_list_and_detail(db_session):
    row = await add_pulse(db_session)
    async with client(db_session) as c:
        listing = (await c.get("/api/pulses", headers=AUTH)).json()
        assert listing["count"] == 1 and listing["items"][0]["pulse_id"] == row.pulse_id
        assert "content" not in listing["items"][0]
        one = (await c.get(f"/api/pulses/{row.pulse_id}", headers=AUTH)).json()
        assert one["content"] == "Top themes" and one["trend"] == {"baseline": True}
        assert (await c.get("/api/pulses/nope", headers=AUTH)).status_code == 404


async def test_sources_come_from_the_registry(db_session):
    async with client(db_session) as c:
        body = (await c.get("/api/sources", headers=AUTH)).json()
    assert body["count"] > 5
    first = body["items"][0]
    assert {"scheme_id", "name", "url", "document_type", "domain", "active"} <= set(first)
    assert all(i["url"].startswith("https://") for i in body["items"])


async def test_runs_newest_first_with_summary(db_session):
    db_session.add_all(
        [
            PipelineRun(pipeline="weekly_loop", trigger="manual", status="succeeded", started_at=NOW, summary='{"outcome": "preview"}'),
            PipelineRun(pipeline="ingestion", trigger="scheduled", status="succeeded", started_at=NOW.replace(hour=8)),
        ]
    )  # fmt: skip
    await db_session.commit()
    async with client(db_session) as c:
        body = (await c.get("/api/runs", headers=AUTH)).json()
        assert [r["pipeline"] for r in body["items"]] == ["weekly_loop", "ingestion"]
        assert body["items"][0]["summary"] == {"outcome": "preview"}
        only = (await c.get("/api/runs?pipeline=ingestion", headers=AUTH)).json()
        assert only["count"] == 1


async def test_alerts_list_and_acknowledge(db_session):
    a = Alert(
        severity="warning", code="stale_corpus", message="The corpus is 9 days old", raised_at=NOW
    )
    db_session.add(a)
    await db_session.commit()
    async with client(db_session) as c:
        assert (await c.get("/api/alerts", headers=AUTH)).json()["count"] == 1
        done = (await c.post(f"/api/alerts/{a.alert_id}/ack", headers=AUTH)).json()
        assert done["acknowledged_at"] is not None
        assert (await c.get("/api/alerts", headers=AUTH)).json()["count"] == 0
        assert (await c.get("/api/alerts?include_acknowledged=true", headers=AUTH)).json()[
            "count"
        ] == 1
        assert (await c.post("/api/alerts/nope/ack", headers=AUTH)).status_code == 404


async def test_the_preview_starts_in_the_background_as_the_caller(db_session):
    from fastapi import FastAPI

    from src.interface.read_api import register_read_routes

    seen: list[str] = []

    async def fake(actor: str) -> None:
        seen.append(actor)

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def tester() -> str:
        return "tester"

    app = FastAPI()
    register_read_routes(app, lambda: factory(), tester, start_preview=fake)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/pulses/preview")
        assert r.status_code == 202 and r.json()["trigger"] == "manual"
        await asyncio.sleep(0.05)
    assert seen == ["tester"]


async def test_a_second_preview_while_one_runs_is_refused(db_session):
    db_session.add(
        PipelineRun(
            pipeline="weekly_loop", trigger="manual", status="running", started_at=datetime.now(UTC)
        )
    )
    await db_session.commit()
    async with client(db_session) as c:
        r = await c.post("/api/pulses/preview", headers=AUTH)
    assert r.status_code == 409 and r.json()["error"] == "run_in_progress"


async def test_a_pulse_returns_its_structure_and_an_old_pulse_returns_none(db_session):
    old = await add_pulse(db_session)
    new = Pulse(
        status="published",
        content="t",
        word_count=1,
        structure_json='{"themes": [{"label": "Fees"}]}',
    )
    db_session.add(new)
    await db_session.commit()
    async with client(db_session) as c:
        assert (await c.get(f"/api/pulses/{old.pulse_id}", headers=AUTH)).json()[
            "structure"
        ] is None
        assert (await c.get(f"/api/pulses/{new.pulse_id}", headers=AUTH)).json()["structure"] == {
            "themes": [{"label": "Fees"}]
        }


async def test_reviews_are_returned_redacted_in_the_asked_order_and_capped(db_session):
    from datetime import date

    from src.core.db import Review

    a = Review(
        hashed_store_id="h1",
        rating=1,
        text_redacted="charges are too high",
        review_date=date(2026, 12, 1),
    )
    b = Review(
        hashed_store_id="h2", rating=5, text_redacted="works well", review_date=date(2026, 12, 2)
    )
    db_session.add_all([a, b])
    await db_session.commit()
    async with client(db_session) as c:
        body = (
            await c.get(
                f"/api/reviews?ids={b.synthetic_review_id},{a.synthetic_review_id},missing",
                headers=AUTH,
            )
        ).json()
        assert [r["review_id"] for r in body["items"]] == [
            b.synthetic_review_id,
            a.synthetic_review_id,
        ]
        assert set(body["items"][0]) == {
            "review_id",
            "rating",
            "review_date",
            "text",
        }  # no store id, no author
        assert (await c.get("/api/reviews", headers=AUTH)).status_code == 422
        many = ",".join(f"id{i}" for i in range(80))
        assert (await c.get(f"/api/reviews?ids={many}", headers=AUTH)).json()["count"] == 0
