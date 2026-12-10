"""End to end, Product to Support (task 4.10): a fee explainer is published by the weekly loop's store, then a
differently worded matching question gets a reply that reuses it and shows its id; the approver counts it."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core import canonical_store as store
from src.core.db import FeeExplainer
from src.response_loop.approval import ApprovalGate
from src.response_loop.canonical_lookup import CanonicalStoreLookup
from src.response_loop.composer import Composer
from src.response_loop.controller import Controller
from src.response_loop.intake import QuestionIntake
from src.response_loop.reviewer import Reviewer
from src.response_loop.store import claim_for_processing, current_draft, list_queue, save_outcome
from tests.unit.test_composer import CLEAN, MID, REGISTRY, SMALL, Stub, answered, pat
from tests.unit.test_composer_canonical import NoModel
from tests.unit.test_controller_flow import OutScan

NOW = datetime(2026, 12, 10, 12, 0)
CHECKED = date(2026, 11, 20)
CONTENT = (
    "- HDFC Mid Cap has an exit load of 1% if redeemed within 1 year.\n"
    "- HDFC Small Cap has an exit load of 1% if redeemed within 1 year."
)
# Not the words of the explainer, and not one a template would match by text.
QUESTION = "If I sell my units early, will there be any exit load to pay?"


async def publish(session) -> FeeExplainer:
    row = FeeExplainer(
        fee_topic="exit_load", content=CONTENT, bullet_count=2, source_link_1=MID,
        source_link_2=SMALL, last_checked=CHECKED,
    )  # fmt: skip
    await store.publish_canonical(session, row, now=NOW)
    await session.commit()
    return row


def controller(db_session, *, compliance=CLEAN):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    return Controller(
        Stub(answered()), Stub(pat()), OutScan(compliance, (CLEAN,)),
        canonical=CanonicalStoreLookup(factory), composer=Composer(REGISTRY, llm=NoModel()),
        reviewer=Reviewer(None, REGISTRY), agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip


async def ask(db_session, text=QUESTION, *, ctl=None):
    q = await QuestionIntake().accept(db_session, text, session_id="s1")
    assert await claim_for_processing(db_session, q.question_id)
    outcome = await (ctl or controller(db_session)).process(q)
    await save_outcome(db_session, outcome)
    return q, outcome


async def test_a_differently_worded_question_reuses_the_published_explainer_and_shows_its_id(
    db_session,
):
    row = await publish(db_session)
    q, outcome = await ask(db_session)
    assert outcome.status == "ready"
    d = await current_draft(db_session, q.question_id)
    assert d.draft_type == "canonical_answer" and d.canonical_explainer_id == row.explainer_id
    assert "HDFC Mid Cap has an exit load of 1% if redeemed within 1 year." in d.reply_text
    assert f"{MID} | {SMALL}" in d.reply_text and "20 Nov 2026" in d.reply_text
    assert row.explainer_id not in d.reply_text  # the id is for the approver, not the customer
    assert (
        d.reviewer_status == "pass"
        and f"Canonical explainer: {row.explainer_id}" in d.routing_reason
    )
    [item] = [i for i in await list_queue(db_session) if i.question_id == q.question_id]
    assert (item.canonical_explainer_id, item.canonical_active) == (row.explainer_id, True)


async def test_approving_it_counts_one_offered_and_one_reuse(db_session):
    row = await publish(db_session)
    q, _ = await ask(db_session)
    d = await current_draft(db_session, q.question_id)
    await ApprovalGate().approve(db_session, q.question_id, version=d.version, actor="u1")
    await db_session.refresh(row)
    assert (row.offered_count, row.reuse_count) == (1, 1)


async def test_a_republished_topic_is_what_the_next_question_reuses(db_session):
    old = await publish(db_session)
    new = FeeExplainer(
        fee_topic="exit_load", content="- HDFC Mid Cap has an exit load of 2% within 1 year.",
        bullet_count=1, source_link_1=MID, source_link_2=SMALL, last_checked=CHECKED,
    )  # fmt: skip
    await store.publish_canonical(db_session, new, now=NOW)
    await db_session.commit()
    q, _ = await ask(db_session)
    d = await current_draft(db_session, q.question_id)
    assert d.canonical_explainer_id == new.explainer_id != old.explainer_id
    assert "2%" in d.reply_text


async def test_without_a_published_explainer_the_same_question_is_answered_from_facts(db_session):
    q, _ = await ask(db_session)
    d = await current_draft(db_session, q.question_id)
    assert d.draft_type == "answer" and d.canonical_explainer_id is None


async def test_a_retired_explainer_is_no_longer_reused(db_session):
    row = await publish(db_session)
    await store.retire(db_session, row.explainer_id, now=NOW)
    await db_session.commit()
    q, _ = await ask(db_session)
    assert (await current_draft(db_session, q.question_id)).canonical_explainer_id is None


async def test_an_unrelated_question_does_not_use_the_explainer(db_session):
    await publish(db_session)
    q, _ = await ask(db_session, "How do I update my bank account?")
    assert (await current_draft(db_session, q.question_id)).canonical_explainer_id is None


async def test_an_advice_question_that_matches_is_refused_not_answered_from_the_explainer(
    db_session,
):
    from tests.unit.test_composer import flagged

    await publish(db_session)
    ctl = controller(db_session, compliance=CLEAN)
    ctl._compliance = Stub(flagged("advice"))
    q, _ = await ask(db_session, "Should I buy this fund given the exit load?", ctl=ctl)
    d = await current_draft(db_session, q.question_id)
    assert d.draft_type == "refusal" and d.canonical_explainer_id is None
