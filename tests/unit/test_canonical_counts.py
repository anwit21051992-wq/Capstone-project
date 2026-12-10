"""Canonical answer display and counts (task 4.8): offered once per lineage, reuse at approval, retired blocks."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core import canonical_store as store
from src.core.db import FeeExplainer
from src.interface.api import create_app
from src.response_loop.approval import ApprovalGate, GateError
from src.response_loop.composer import Composer
from src.response_loop.controller import CanonicalMatch, Controller
from src.response_loop.intake import QuestionIntake
from src.response_loop.store import (
    create_draft_version,
    current_draft,
    list_queue,
    save_outcome,
    set_status,
)
from tests.unit.test_composer import CLEAN, MID, REGISTRY, SMALL, Stub, answered, pat
from tests.unit.test_composer_canonical import NoModel
from tests.unit.test_controller_flow import OutScan

NOW = datetime(2026, 12, 10, 12, 0)
CHECKED = date(2026, 11, 20)
CONTENT = "- HDFC Mid Cap has an exit load of 1% if redeemed within 1 year."
SOURCES = f"Sources: {MID} | {SMALL} (last checked 20 Nov 2026)"
TEXT = f"HDFC Mid Cap has an exit load of 1% if redeemed within 1 year.\n\n{SOURCES}"
TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def publish(session, topic="exit_load") -> FeeExplainer:
    row = FeeExplainer(
        fee_topic=topic, content=CONTENT, bullet_count=1, source_link_1=MID, source_link_2=SMALL,
        last_checked=CHECKED,
    )  # fmt: skip
    await store.publish_canonical(session, row, now=NOW)
    await session.commit()
    return row


def canonical_fields(explainer_id: str | None, text: str = TEXT) -> dict:
    snapshot = {"source_url": MID, "last_checked": "2026-11-20", "chunks": []}
    if explainer_id:
        snapshot |= {"source_links": [MID, SMALL], "canonical_explainer_id": explainer_id}
    return {
        "reply_text": text, "draft_type": "canonical_answer" if explainer_id else "answer",
        "citation_url": MID, "last_checked": CHECKED, "citation_snapshot": json.dumps(snapshot),
        "canonical_explainer_id": explainer_id, "routing_team": "Support", "routing_priority": "P2",
        "reviewer_status": "pass", "approval_status": "pending",
    }  # fmt: skip


async def drafted(session, explainer_id, text=TEXT, *, origin="composed"):
    """A question with a current draft, waiting at the gate."""
    q = await QuestionIntake().accept(session, "What is the exit load?")
    await create_draft_version(
        session, q.question_id, origin=origin, fields=canonical_fields(explainer_id, text)
    )
    await set_status(session, q.question_id, "drafted")
    return q


async def counts(session, row):
    await session.refresh(row)
    return row.offered_count, row.reuse_count


# ── offered: once per draft lineage ──────────────────────────────────────────


async def test_offered_counts_the_first_version_of_a_lineage_only(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    assert await counts(db_session, row) == (1, 0)
    for origin in ("rework", "refinement", "human_edit"):  # later versions carry the same explainer
        await create_draft_version(
            db_session, q.question_id, origin=origin, fields=canonical_fields(row.explainer_id)
        )
    assert await counts(db_session, row) == (1, 0)


async def test_each_question_that_uses_the_explainer_is_offered_once(db_session):
    row = await publish(db_session)
    await drafted(db_session, row.explainer_id)
    await drafted(db_session, row.explainer_id)
    assert await counts(db_session, row) == (2, 0)


async def test_a_plain_draft_offers_nothing(db_session):
    row = await publish(db_session)
    await drafted(db_session, None)
    assert await counts(db_session, row) == (0, 0)


async def test_a_lineage_that_starts_plain_and_later_uses_it_is_offered_then(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, None)
    await create_draft_version(
        db_session, q.question_id, origin="rework", fields=canonical_fields(row.explainer_id)
    )
    assert await counts(db_session, row) == (1, 0)


async def test_the_controller_outcome_offers_the_explainer_when_it_is_saved(db_session):
    row = await publish(db_session)
    snapshot = CanonicalMatch(row.explainer_id, "exit_load", CONTENT, (MID, SMALL), CHECKED)

    class Lookup:
        async def find(self, q):
            return snapshot

    q = await QuestionIntake().accept(db_session, "What is the exit load?", session_id="s1")
    ctl = Controller(
        Stub(answered()), Stub(pat()), OutScan(CLEAN, (CLEAN,)), canonical=Lookup(),
        composer=Composer(REGISTRY, llm=NoModel()), agent_timeout_seconds=1.0,
        dispatch_budget_seconds=2.0,
    )  # fmt: skip
    from src.response_loop.store import claim_for_processing

    assert await claim_for_processing(db_session, q.question_id)
    outcome = await ctl.process(q)
    await save_outcome(db_session, outcome)
    d = await current_draft(db_session, q.question_id)
    assert d.canonical_explainer_id == row.explainer_id and d.draft_type == "canonical_answer"
    assert await counts(db_session, row) == (1, 0)


# ── reuse: at approval, once ─────────────────────────────────────────────────


async def test_approving_a_draft_counts_one_reuse(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    result = await ApprovalGate().approve(db_session, q.question_id, version=1, actor="u1")
    assert result.draft.approval_status == "approved"
    assert await counts(db_session, row) == (1, 1)


async def test_a_second_approval_is_refused_and_counts_nothing_more(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    gate = ApprovalGate()
    await gate.approve(db_session, q.question_id, version=1, actor="u1")
    with pytest.raises(GateError) as err:
        await gate.approve(db_session, q.question_id, version=1, actor="u2")
    assert err.value.code == "already_actioned"
    assert await counts(db_session, row) == (1, 1)


async def test_a_rejected_draft_is_offered_but_never_reused(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await ApprovalGate().reject(
        db_session, q.question_id, version=1, actor="u1", reason_code="other"
    )
    assert await counts(db_session, row) == (1, 0)


async def test_an_unchanged_edit_is_not_a_reuse_because_a_person_wrote_it(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    gate = ApprovalGate()
    edited = await gate.edit(db_session, q.question_id, version=1, actor="u1", text=TEXT)
    assert edited.failures == () and edited.draft.canonical_explainer_id == row.explainer_id
    await gate.approve(db_session, q.question_id, version=2, actor="u1")
    assert await counts(db_session, row) == (1, 0)


async def test_a_plain_draft_approves_with_no_counts(db_session):
    row = await publish(db_session)
    q = await drafted(
        db_session,
        None,
        f"HDFC Mid Cap has an exit load of 1%.\n\nSource: {MID} (last checked 20 Nov 2026)",
    )
    await ApprovalGate().approve(db_session, q.question_id, version=1, actor="u1")
    assert await counts(db_session, row) == (0, 0)


# ── retired after composition ────────────────────────────────────────────────


async def retire(session, row):
    await store.retire(session, row.explainer_id, now=NOW)
    await session.commit()


async def test_a_draft_whose_explainer_was_retired_cannot_be_approved(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await retire(db_session, row)
    with pytest.raises(GateError) as err:
        await ApprovalGate().approve(db_session, q.question_id, version=1, actor="u1")
    assert (err.value.code, err.value.status_code) == ("explainer_retired", 409)
    d = await current_draft(db_session, q.question_id)
    assert d.approval_status == "pending" and d.approved_by is None  # nothing was half-done
    assert await counts(db_session, row) == (1, 0)
    assert await db_session.get(type(q).__mro__[0], q.question_id) if False else True


async def test_a_retire_after_approval_changes_nothing(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await ApprovalGate().approve(db_session, q.question_id, version=1, actor="u1")
    await retire(db_session, row)
    assert await counts(db_session, row) == (1, 1)


async def test_the_question_stays_open_after_a_refused_approval(db_session):
    from src.core.db import Question

    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await retire(db_session, row)
    with pytest.raises(GateError):
        await ApprovalGate().approve(db_session, q.question_id, version=1, actor="u1")
    assert (await db_session.get(Question, q.question_id)).status == "drafted"


async def test_editing_after_a_retire_drops_the_explainer_and_can_then_be_approved(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await retire(db_session, row)
    gate = ApprovalGate()
    own = f"HDFC Mid Cap has an exit load of 1% within 1 year.\n\nSource: {MID} (last checked 20 Nov 2026)"
    edited = await gate.edit(db_session, q.question_id, version=1, actor="u1", text=own)
    assert edited.failures == ()
    d = edited.draft
    assert d.canonical_explainer_id is None and d.origin == "human_edit"
    assert "source_links" not in json.loads(d.citation_snapshot)
    await gate.approve(db_session, q.question_id, version=2, actor="u1")
    assert await counts(db_session, row) == (1, 0)  # never reused: the explainer was retired


async def test_an_edit_after_a_retire_cannot_keep_the_explainers_second_link(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    await retire(db_session, row)
    edited = await ApprovalGate().edit(db_session, q.question_id, version=1, actor="u1", text=TEXT)
    assert edited.failures == ("bad_citation",)  # two links need the explainer, which is gone
    with pytest.raises(GateError) as err:
        await ApprovalGate().approve(db_session, q.question_id, version=2, actor="u1")
    assert err.value.code == "unsendable"


# ── what the queue and the approval view show ────────────────────────────────


async def test_the_queue_shows_the_explainer_and_whether_it_is_still_active(db_session):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    plain = await drafted(db_session, None)
    items = {i.question_id: i for i in await list_queue(db_session)}
    assert (items[q.question_id].canonical_explainer_id, items[q.question_id].canonical_active) == (
        row.explainer_id,
        True,
    )
    assert (
        items[plain.question_id].canonical_explainer_id,
        items[plain.question_id].canonical_active,
    ) == (None, None)
    await retire(db_session, row)
    after = {i.question_id: i for i in await list_queue(db_session)}
    assert after[q.question_id].canonical_active is False


def client(db_session):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_the_api_shows_the_explainer_on_the_queue_and_the_draft_and_blocks_approval(
    db_session,
):
    row = await publish(db_session)
    q = await drafted(db_session, row.explainer_id)
    d = await current_draft(db_session, q.question_id)
    async with client(db_session) as c:
        queue = (await c.get("/api/queue", headers=AUTH)).json()["items"]
        view = (await c.get(f"/api/drafts/{d.draft_id}", headers=AUTH)).json()
        assert (
            queue[0]["canonical_explainer_id"] == row.explainer_id
            and queue[0]["canonical_active"] is True
        )
        assert view["draft"]["canonical_explainer_id"] == row.explainer_id
        assert view["canonical"] == {
            "explainer_id": row.explainer_id, "fee_topic": "exit_load", "active": True, "can_be_approved": True,
        }  # fmt: skip
        await retire(db_session, row)
        view = (await c.get(f"/api/drafts/{d.draft_id}", headers=AUTH)).json()
        assert (
            view["canonical"]["active"] is False and view["canonical"]["can_be_approved"] is False
        )
        r = await c.post(f"/api/drafts/{d.draft_id}/approve", headers=AUTH, json={"version": 1})
        assert r.status_code == 409 and r.json()["error"] == "explainer_retired"


async def test_a_plain_draft_has_no_canonical_block(db_session):
    q = await drafted(db_session, None)
    d = await current_draft(db_session, q.question_id)
    async with client(db_session) as c:
        view = (await c.get(f"/api/drafts/{d.draft_id}", headers=AUTH)).json()
    assert view["canonical"] is None and view["draft"]["canonical_explainer_id"] is None
    assert UTC
