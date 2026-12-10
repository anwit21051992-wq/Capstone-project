"""Cross-loop edge cases (task 4.12): the cases that need both loops at once. Single-loop cases live with their
tasks (see the table in the plan); this file adds the ones that were missing end to end."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core import canonical_store as store
from src.core.db import FeeExplainer, Pulse
from src.response_loop.approval import ApprovalGate, GateError
from src.response_loop.canonical_lookup import CanonicalStoreLookup
from src.response_loop.composer import Composer
from src.response_loop.controller import Controller
from src.response_loop.reviewer import Reviewer
from src.response_loop.store import (
    claim_for_processing,
    create_draft_version,
    current_draft,
    save_outcome,
)
from tests.unit.test_canonical_counts import canonical_fields
from tests.unit.test_composer import CLEAN, FACT, MID, REGISTRY, SMALL, Stub, answered, pat
from tests.unit.test_composer_canonical import NoModel
from tests.unit.test_controller_flow import OutScan
from tests.unit.test_product_to_support_e2e import CHECKED, NOW, QUESTION, publish
from tests.unit.test_pulse_generator import END, three_themes
from tests.unit.test_signal_threshold import KEY
from tests.unit.test_support_to_product_e2e import ask_at
from tests.unit.test_weekly_pipeline import add_ingestion, build

LARGE = REGISTRY.get_scheme("hdfc-large-cap").source_url


def controller(db_session, facts):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    return Controller(
        Stub(facts), Stub(pat()), OutScan(CLEAN, (CLEAN,)), canonical=CanonicalStoreLookup(factory),
        composer=Composer(REGISTRY, llm=NoModel()), reviewer=Reviewer(None, REGISTRY),
        agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip


async def ask(db_session, facts, text=QUESTION):
    from src.response_loop.intake import QuestionIntake

    q = await QuestionIntake().accept(db_session, text, session_id="s1")
    assert await claim_for_processing(db_session, q.question_id)
    await save_outcome(db_session, await controller(db_session, facts).process(q))
    return q


# ── the explainer cites two sample schemes; the question is about another ────


async def test_a_scheme_the_explainer_does_not_cite_is_answered_from_facts_never_stretched(
    db_session,
):
    row = await publish(db_session)  # cites Mid Cap and Small Cap
    large = answered("The exit load of HDFC Large Cap is 2%.", url=LARGE)
    q = await ask(db_session, large, "What is the exit load for the Large Cap fund?")
    d = await current_draft(db_session, q.question_id)
    assert d.draft_type == "answer" and d.canonical_explainer_id is None
    assert d.citation_url == LARGE and d.reply_text.count("http") == 1 and "2%" in d.reply_text
    assert "HDFC Mid Cap has an exit load" not in d.reply_text
    await db_session.refresh(row)
    assert (row.offered_count, row.reuse_count) == (0, 0)  # never offered, so nothing to count


async def test_a_scheme_the_explainer_cites_still_gets_the_explainer(db_session):
    row = await publish(db_session)
    q = await ask(db_session, answered(url=SMALL))
    d = await current_draft(db_session, q.question_id)
    assert d.canonical_explainer_id == row.explainer_id


# ── partial coverage ─────────────────────────────────────────────────────────


async def test_a_part_the_explainer_cannot_answer_is_said_to_be_missing(db_session):
    await publish(db_session)
    facts = answered(f"{FACT} (Not covered by the available sources: today's NAV.)")
    q = await ask(db_session, facts, "What is the exit load, and what is today's NAV?")
    d = await current_draft(db_session, q.question_id)
    assert d.draft_type == "canonical_answer"
    assert d.reply_text.count("(Not covered by the available sources: today's NAV.)") == 1


# ── retire while in flight ───────────────────────────────────────────────────


async def test_retired_after_the_draft_is_saved_blocks_approval_and_keeps_the_offer_count(
    db_session,
):
    row = await publish(db_session)
    q = await ask(db_session, answered())
    d = await current_draft(db_session, q.question_id)
    assert d.canonical_explainer_id == row.explainer_id
    await store.retire(db_session, row.explainer_id, now=NOW)
    await db_session.commit()
    with pytest.raises(GateError) as err:
        await ApprovalGate().approve(db_session, q.question_id, version=d.version, actor="u1")
    assert err.value.code == "explainer_retired"
    await db_session.refresh(row)
    assert (row.offered_count, row.reuse_count) == (1, 0) and row.retired_at is not None


async def test_the_next_question_after_a_retire_does_not_use_it_and_a_new_one_takes_over(
    db_session,
):
    old = await publish(db_session)
    await store.retire(db_session, old.explainer_id, now=NOW)
    new = FeeExplainer(
        fee_topic="exit_load", content="- HDFC Mid Cap has an exit load of 2% within 1 year.",
        bullet_count=1, source_link_1=MID, source_link_2=SMALL, last_checked=CHECKED,
    )  # fmt: skip
    await store.publish_canonical(db_session, new, now=NOW)
    await db_session.commit()
    q = await ask(db_session, answered())
    assert (
        await current_draft(db_session, q.question_id)
    ).canonical_explainer_id == new.explainer_id


# ── a retired explainer plus a refinement ────────────────────────────────────


async def test_a_refinement_that_carries_a_retired_explainer_still_cannot_be_approved(db_session):
    # The refiner (task 3.11) is not built, so this proves the safety net: whatever creates the version,
    # the gate refuses a retired explainer at approval. Offered is not counted again for the new version.
    row = await publish(db_session)
    q = await ask(db_session, answered())
    await store.retire(db_session, row.explainer_id, now=NOW)
    await db_session.commit()
    new = await create_draft_version(
        db_session, q.question_id, origin="refinement", fields=canonical_fields(row.explainer_id)
    )
    with pytest.raises(GateError) as err:
        await ApprovalGate().approve(db_session, q.question_id, version=new.version, actor="u1")
    assert err.value.code == "explainer_retired"
    await db_session.refresh(row)
    assert (row.offered_count, row.reuse_count) == (1, 0)


# ── window-boundary timing across the loops ──────────────────────────────────


async def test_a_signal_that_opens_after_the_pulse_week_ends_is_reported_by_the_next_pulse(
    db_session,
):
    result, _ = await three_themes(db_session)
    await add_ingestion(db_session)
    await db_session.commit()
    for n in range(5):  # all five arrive after the pulse's data horizon, within the last 7 days
        sig = await ask_at(db_session, END + timedelta(days=1, hours=n), n)
    assert sig is not None and sig.occurrence_count == 5
    pipe, _, _ = build(result)
    assert (await pipe.run(db_session)).outcome == "published"
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert f"{KEY}: 5 questions" in pulse.content
