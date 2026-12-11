"""The pulse as data (tasks 5.5, 5.8): stored with the text, from the same draft, for the interface."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from src.core.db import Pulse, Review
from tests.unit.test_pulse_generator import three_themes
from tests.unit.test_weekly_pipeline import add_ingestion, build


@pytest.fixture
async def week(db_session):
    result, reviews = await three_themes(db_session)
    await add_ingestion(db_session)
    await db_session.commit()
    return result, reviews


async def stored(session) -> dict:
    pulse = (await session.execute(select(Pulse))).scalar_one()
    assert pulse.structure_json
    return json.loads(pulse.structure_json)


async def test_a_published_pulse_stores_its_themes_with_review_ids_quotes_and_actions(
    db_session, week
):
    result, _ = week
    pipe, _, _ = build(result)
    assert (await pipe.run(db_session)).outcome == "published"
    s = await stored(db_session)
    assert 1 <= len(s["themes"]) <= 3 and s["review_count"] > 0 and s["taxonomy_version"] >= 1
    pulse_text = (await db_session.execute(select(Pulse))).scalar_one().content
    ids = {r for r in (await db_session.execute(select(Review.synthetic_review_id))).scalars()}
    for t in s["themes"]:
        assert (
            t["label"] in pulse_text
            and t["count"] == len(t["review_ids"])
            and set(t["review_ids"]) <= ids
        )
        assert t["quote"] is None or (
            t["quote"]["review_id"] in t["review_ids"] and t["quote"]["text"] in pulse_text
        )
    assert [t["rank"] for t in s["themes"]] == sorted(t["rank"] for t in s["themes"])
    assert 0 <= s["other_share"] <= 1


async def test_the_first_pulse_is_a_baseline_with_no_comparison(db_session, week):
    result, _ = week
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    s = await stored(db_session)
    assert s["trend_status"] == "baseline"
    assert all(t["trend"] is None or t["trend"]["previous_share"] is None for t in s["themes"])


async def test_a_preview_stores_the_structure_too(db_session, week):
    result, _ = week
    pipe, _, _ = build(result)
    assert (await pipe.run(db_session, trigger="manual")).is_preview
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert pulse.status == "preview" and json.loads(pulse.structure_json)["themes"]


async def test_the_structure_holds_no_author_or_store_id(db_session, week):
    result, _ = week
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    raw = (await db_session.execute(select(Pulse))).scalar_one().structure_json
    hashes = [h for h in (await db_session.execute(select(Review.hashed_store_id))).scalars()]
    assert not any(h in raw for h in hashes)
