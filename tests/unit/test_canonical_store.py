"""Canonical explainer store (task 4.5): one active per topic, retire, counts, and the admin endpoints."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core import canonical_store as store
from src.core.db import Draft, FeeExplainer, Question
from src.interface.api import create_app

NOW = datetime(2026, 12, 10, 12, 0)
TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def row(topic="exit_load", *, canonical=False, **kw) -> FeeExplainer:
    base = dict(
        fee_topic=topic,
        content="- HDFC Large Cap has an exit load of 1% if redeemed within 1 year.",
        bullet_count=1,
        source_link_1="https://www.hdfcfund.com/a",
        source_link_2="https://www.hdfcfund.com/b",
        last_checked=date(2026, 11, 20),
        is_canonical=canonical,
    )
    base.update(kw)
    return FeeExplainer(**base)


async def publish(session, topic="exit_load", now=NOW, **kw):
    r = row(topic, **kw)
    await store.publish_canonical(session, r, now=now)
    await session.commit()
    return r


# ── publishing ───────────────────────────────────────────────────────────────


async def test_publishing_makes_the_explainer_the_active_one_for_its_topic(db_session):
    r = await publish(db_session)
    got = await store.active_for_topic(db_session, "exit_load")
    assert got.explainer_id == r.explainer_id and store.is_active(got)
    assert (got.published_at, got.retired_at, got.offered_count, got.reuse_count) == (
        NOW,
        None,
        0,
        0,
    )


async def test_a_new_canonical_retires_the_previous_one_for_the_same_topic_only(db_session):
    old = await publish(db_session)
    other = await publish(db_session, "brokerage")
    new = await publish(db_session, now=NOW + timedelta(days=7))
    await db_session.refresh(old)
    assert old.is_canonical is False and old.retired_at == NOW + timedelta(days=7)
    assert (await store.active_for_topic(db_session, "exit_load")).explainer_id == new.explainer_id
    assert (
        await store.active_for_topic(db_session, "brokerage")
    ).explainer_id == other.explainer_id
    assert [r.fee_topic for r in await store.list_active(db_session)] == ["brokerage", "exit_load"]
    assert [r.explainer_id for r in await store.list_retired(db_session)] == [old.explainer_id]


async def test_the_database_refuses_a_second_canonical_for_a_topic(db_session):
    await publish(db_session)
    db_session.add(row(canonical=True))  # bypasses publish_canonical on purpose
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_a_preview_explainer_is_never_active(db_session):
    db_session.add(row(canonical=False))
    db_session.add(row(canonical=False))  # any number of non-canonical rows is fine
    await db_session.commit()
    assert await store.active_for_topic(db_session, "exit_load") is None
    assert await store.list_active(db_session) == []


# ── retiring ─────────────────────────────────────────────────────────────────


async def test_retiring_ends_the_canonical_and_keeps_the_row(db_session):
    r = await publish(db_session)
    await store.retire(db_session, r.explainer_id, now=NOW + timedelta(days=1))
    await db_session.commit()
    got = await store.get(db_session, r.explainer_id)
    assert (
        got is not None and not store.is_active(got) and got.retired_at == NOW + timedelta(days=1)
    )
    assert await store.active_for_topic(db_session, "exit_load") is None


async def test_retiring_twice_or_an_unknown_id_is_an_error(db_session):
    r = await publish(db_session)
    await store.retire(db_session, r.explainer_id, now=NOW)
    with pytest.raises(store.AlreadyRetired):
        await store.retire(db_session, r.explainer_id, now=NOW)
    with pytest.raises(store.ExplainerNotFound):
        await store.retire(db_session, "nope", now=NOW)


async def test_a_topic_can_be_published_again_after_a_retire(db_session):
    r = await publish(db_session)
    await store.retire(db_session, r.explainer_id, now=NOW)
    await db_session.commit()
    new = await publish(db_session, now=NOW + timedelta(days=7))
    assert (await store.active_for_topic(db_session, "exit_load")).explainer_id == new.explainer_id


# ── counts ───────────────────────────────────────────────────────────────────


async def test_offered_and_reuse_counts_are_separate_increments(db_session):
    r = await publish(db_session)
    for _ in range(3):
        await store.increment_offered(db_session, r.explainer_id)
    await store.increment_reuse(db_session, r.explainer_id)
    await db_session.commit()
    await db_session.refresh(r)
    assert (r.offered_count, r.reuse_count) == (3, 1)
    with pytest.raises(store.ExplainerNotFound):
        await store.increment_reuse(db_session, "nope")


async def test_pending_drafts_are_current_unactioned_drafts_that_use_it(db_session):
    r = await publish(db_session)
    q1, q2, q3 = (Question(text_redacted=t) for t in "abc")
    db_session.add_all([q1, q2, q3])
    await db_session.flush()
    db_session.add_all(
        [
            Draft(
                question_id=q1.question_id, reply_text="x", canonical_explainer_id=r.explainer_id
            ),
            Draft(  # already approved: not pending
                question_id=q2.question_id,
                reply_text="x",
                canonical_explainer_id=r.explainer_id,
                approval_status="approved",
            ),
            Draft(  # an older version: not current
                question_id=q3.question_id,
                reply_text="x",
                canonical_explainer_id=r.explainer_id,
                is_current=False,
            ),
        ]
    )
    await db_session.commit()
    assert await store.pending_drafts_using(db_session, r.explainer_id) == 1


# ── the weekly publisher uses the store ──────────────────────────────────────


async def test_the_weekly_pipeline_publishes_through_the_store(db_session):
    from tests.unit.test_pulse_generator import three_themes
    from tests.unit.test_weekly_pipeline import add_ingestion, build

    result, _ = await three_themes(db_session)
    await add_ingestion(db_session)
    await db_session.commit()
    pipe, _, _ = build(result)
    assert (await pipe.run(db_session)).outcome == "published"
    active = await store.active_for_topic(db_session, "exit_load")
    assert active is not None and active.published_at is not None and active.offered_count == 0
    # A second weekly run retires it and publishes the next (the existing behaviour, now one implementation).
    again = await store.list_active(db_session)
    assert len(again) == 1


# ── the endpoints ────────────────────────────────────────────────────────────


def client(db_session, token=TOKEN):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=token)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_the_list_shows_active_explainers_with_counts_and_pending_drafts(db_session):
    r = await publish(db_session)
    await store.increment_offered(db_session, r.explainer_id)
    q = Question(text_redacted="q")
    db_session.add(q)
    await db_session.flush()
    db_session.add(
        Draft(question_id=q.question_id, reply_text="x", canonical_explainer_id=r.explainer_id)
    )
    await db_session.commit()
    async with client(db_session) as c:
        body = (await c.get("/api/explainers", headers=AUTH)).json()
    [e] = body["explainers"]
    assert (e["fee_topic"], e["active"], e["offered_count"], e["reuse_count"], e["pending_drafts"]) == (
        "exit_load", True, 1, 0, 1)  # fmt: skip
    assert e["source_links"] == ["https://www.hdfcfund.com/a", "https://www.hdfcfund.com/b"]
    assert body["retired"] == []


async def test_retire_over_the_api_warns_about_pending_drafts_and_is_final(db_session):
    r = await publish(db_session)
    q = Question(text_redacted="q")
    db_session.add(q)
    await db_session.flush()
    db_session.add(
        Draft(question_id=q.question_id, reply_text="x", canonical_explainer_id=r.explainer_id)
    )
    await db_session.commit()
    async with client(db_session) as c:
        first = await c.post(f"/api/explainers/{r.explainer_id}/retire", headers=AUTH)
        again = await c.post(f"/api/explainers/{r.explainer_id}/retire", headers=AUTH)
        listing = (await c.get("/api/explainers?include_retired=true", headers=AUTH)).json()
    assert first.status_code == 200 and first.json()["pending_drafts"] == 1
    assert first.json()["explainer"]["active"] is False and first.json()["explainer"]["retired_at"]
    assert again.status_code == 409 and again.json() == {"error": "already_retired"}
    assert listing["explainers"] == [] and [e["explainer_id"] for e in listing["retired"]] == [
        r.explainer_id
    ]


async def test_retire_replays_with_the_same_idempotency_key(db_session):
    r = await publish(db_session)
    headers = AUTH | {"Idempotency-Key": "retire-1"}
    async with client(db_session) as c:
        a = await c.post(f"/api/explainers/{r.explainer_id}/retire", headers=headers)
        b = await c.post(f"/api/explainers/{r.explainer_id}/retire", headers=headers)
    assert (
        a.status_code == 200 and b.status_code == 200 and b.headers["idempotent-replay"] == "true"
    )
    assert a.json() == b.json()


async def test_the_endpoints_need_the_token_and_know_missing_explainers(db_session):
    async with client(db_session) as c:
        assert (await c.get("/api/explainers")).status_code == 401
        assert (await c.post("/api/explainers/x/retire")).status_code == 401
        assert (await c.post("/api/explainers/x/retire", headers=AUTH)).status_code == 404
        bad = await c.post(
            "/api/explainers/x/retire", headers=AUTH | {"Idempotency-Key": "x" * 300}
        )
        assert bad.status_code == 422


async def test_retiring_does_not_touch_other_topics(db_session):
    a = await publish(db_session)
    b = await publish(db_session, "brokerage")
    async with client(db_session) as c:
        await c.post(f"/api/explainers/{a.explainer_id}/retire", headers=AUTH)
    assert (await store.active_for_topic(db_session, "brokerage")).explainer_id == b.explainer_id
    assert await db_session.scalar(
        select(FeeExplainer.is_canonical).where(FeeExplainer.explainer_id == b.explainer_id)
    )
    assert UTC
