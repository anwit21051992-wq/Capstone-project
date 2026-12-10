"""Question queue and versioned draft store (task 3.13): versions, one current draft, actions, queue order."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.core.db import Draft, Question
from src.response_loop.compliance_agent import ComplianceResult, OutboundDraft
from src.response_loop.controller import Controller, ReviewResult
from src.response_loop.intake import AcceptedQuestion, QuestionIntake
from src.response_loop.store import (
    StaleDraft,
    add_action,
    claim_for_processing,
    create_draft_version,
    current_draft,
    draft_history,
    list_actions,
    list_queue,
    save_outcome,
    set_status,
)
from tests.unit.test_controller import ANSWERED, CLEAN, FACTS_DOWN, URL, Stub, flagged, pattern
from tests.unit.test_controller_flow import OutScan, Rev, out_flagged

SNAP = {
    "source_url": URL,
    "last_checked": "2026-12-01",
    "chunks": [{"chunk_id": "c1", "content_hash": "h1"}],
}


@dataclass
class Draft_:
    draft_type: str
    reply_text: str
    kind: str = "model"
    priority: str = "P2"
    tokens_used: int = 0
    fallback_reason: str | None = None
    last_checked: date | None = date(2026, 12, 1)
    snapshot: dict | None = field(default_factory=lambda: dict(SNAP))
    canonical_explainer_id: str | None = None
    citation_url: str | None = URL

    @property
    def composer_source(self):
        return self.kind

    @property
    def routing(self):
        return SimpleNamespace(
            team="Support · Fees", priority=self.priority, text="Team: Support · Fees"
        )

    def outbound(self):
        return OutboundDraft(self.reply_text, self.draft_type, URL, model_written=True)


class Composer:
    def __init__(self, priority="P2"):
        self.priority = priority

    async def compose(self, agg, *, shorter=False):
        return Draft_(
            agg.draft_type,
            "model reply" if agg.draft_type != "needs_human" else "",
            priority=self.priority,
        )

    def compose_template(self, agg, *, shorter=False, log_it=True):
        return Draft_(agg.draft_type, "template reply", "template", self.priority)


async def make_question(session, text="What is the exit load?", **kw) -> AcceptedQuestion:
    return await QuestionIntake().accept(session, text, **kw)


async def run(
    session,
    *,
    facts=ANSWERED,
    outs=(CLEAN,),
    reviewer=None,
    inbound=CLEAN,
    text="What is the exit load?",
):
    q = await make_question(session, text, session_id="sess-1")
    ctl = Controller(
        Stub(facts), Stub(pattern()), OutScan(inbound, outs), composer=Composer(),
        reviewer=reviewer or Rev(ReviewResult("pass")), agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip
    assert await claim_for_processing(session, q.question_id)
    return q, await ctl.process(q)


# ── Outcomes become rows ──────────────────────────────────────────────────────


async def test_a_clean_outcome_is_one_current_version_and_a_drafted_question(db_session):
    q, outcome = await run(db_session)
    saved = await save_outcome(db_session, outcome)
    assert len(saved) == 1
    d = await current_draft(db_session, q.question_id)
    assert (d.version, d.origin, d.is_current, d.parent_draft_id) == (1, "composed", True, None)
    assert (d.draft_type, d.reply_text, d.reviewer_status, d.approval_status) == (
        "answer",
        "model reply",
        "pass",
        "pending",
    )
    assert (d.facts_status, d.pattern_classification, d.composer_source) == (
        "answered",
        "recurring",
        "model",
    )
    assert (d.citation_url, d.last_checked, d.routing_team, d.routing_priority) == (
        URL,
        date(2026, 12, 1),
        "Support · Fees",
        "P2",
    )
    assert '"chunk_id": "c1"' in d.citation_snapshot and d.approved_text_hash is None
    question = await db_session.get(Question, q.question_id)
    assert (question.status, question.cluster_key, question.compliance_flags) == (
        "drafted",
        "fees_charges:exit_load",
        None,
    )
    assert question.processing_started_at is None and question.session_id == "sess-1"


async def test_a_rework_is_a_second_version_linked_to_the_first_and_logged(db_session):
    q, outcome = await run(db_session, outs=(out_flagged("advice"), CLEAN))
    await save_outcome(db_session, outcome)
    history = await draft_history(db_session, q.question_id)
    assert [(d.version, d.origin, d.is_current) for d in history] == [
        (1, "composed", False),
        (2, "rework", True),
    ]
    assert history[1].parent_draft_id == history[0].draft_id
    assert (history[0].reviewer_status, history[0].reviewer_flags) == (
        "hard_fail",
        "advice_language",
    )
    assert (history[1].reviewer_status, history[1].rework_count) == ("pass", 1)
    assert (
        history[0].reply_text == "model reply" and history[1].reply_text == "template reply"
    )  # the first is kept
    actions = await list_actions(db_session, q.question_id)
    assert [(a.action, a.actor, a.detail, a.round, a.draft_id) for a in actions] == [
        ("rework", "controller", "advice_language", 1, history[1].draft_id)
    ]


async def test_a_second_hard_fail_is_stored_flagged_and_drafted(db_session):
    q, outcome = await run(db_session, reviewer=Rev(ReviewResult("fail", ("uncited_claim",))))
    await save_outcome(db_session, outcome)
    last = await current_draft(db_session, q.question_id)
    assert (last.reviewer_status, last.reviewer_flags, last.version) == (
        "flagged",
        "uncited_claim",
        2,
    )
    assert (await db_session.get(Question, q.question_id)).status == "drafted"


async def test_needs_human_stores_an_empty_reply_and_the_status(db_session):
    q, outcome = await run(db_session, facts=FACTS_DOWN)
    await save_outcome(db_session, outcome)
    d = await current_draft(db_session, q.question_id)
    assert (d.draft_type, d.reply_text, d.reviewer_status) == ("needs_human", "", "pending")
    assert (await db_session.get(Question, q.question_id)).status == "needs_human"


async def test_incomplete_checks_and_compliance_flags_are_stored_by_name(db_session):
    down = ComplianceResult("unavailable", reason="llm_budget:tpm", mode="outbound")
    q, outcome = await run(
        db_session, outs=(down,), reviewer=Rev(ReviewResult("unavailable", reason="x"))
    )
    await save_outcome(db_session, outcome)
    d = await current_draft(db_session, q.question_id)
    assert (
        d.incomplete_checks == "compliance_out_unavailable,reviewer_unavailable"
        and d.reviewer_status == "unavailable"
    )
    q2, o2 = await run(
        db_session, inbound=flagged("advice", "returns"), text="Should I buy it, what returns?"
    )
    await save_outcome(db_session, o2)
    assert (await db_session.get(Question, q2.question_id)).compliance_flags == "advice,returns"


async def test_saving_an_unknown_question_is_an_error(db_session):
    _, outcome = await run(db_session)
    await db_session.delete(await db_session.get(Question, outcome.aggregate.question_id))
    await db_session.commit()
    with pytest.raises(LookupError):
        await save_outcome(db_session, outcome)


# ── Versions ──────────────────────────────────────────────────────────────────


async def test_a_new_version_keeps_the_old_row_and_moves_current(db_session):
    q, outcome = await run(db_session)
    await save_outcome(db_session, outcome)
    first = await current_draft(db_session, q.question_id)
    v2 = await create_draft_version(
        db_session,
        q.question_id,
        origin="human_edit",
        fields={"reply_text": "edited"},
        expected_parent=first.draft_id,
    )
    assert (v2.version, v2.parent_draft_id, v2.origin) == (2, first.draft_id, "human_edit")
    rows = await draft_history(db_session, q.question_id)
    assert [d.is_current for d in rows] == [False, True] and rows[0].reply_text == "model reply"


async def test_a_stale_parent_is_refused_and_changes_nothing(db_session):
    q, outcome = await run(db_session)
    await save_outcome(db_session, outcome)
    first = await current_draft(db_session, q.question_id)
    await create_draft_version(
        db_session, q.question_id, origin="refinement", fields={"reply_text": "r"}
    )
    with pytest.raises(StaleDraft):
        await create_draft_version(
            db_session,
            q.question_id,
            origin="human_edit",
            fields={"reply_text": "e"},
            expected_parent=first.draft_id,
        )
    assert len(await draft_history(db_session, q.question_id)) == 2


async def test_the_database_allows_only_one_current_draft_per_question(db_session):
    q, outcome = await run(db_session)
    await save_outcome(db_session, outcome)
    db_session.add(Draft(question_id=q.question_id, version=9, is_current=True, reply_text="x"))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_two_current_drafts_for_different_questions_are_fine(db_session):
    for _ in range(2):
        q, outcome = await run(db_session)
        await save_outcome(db_session, outcome)
    assert (
        len(
            (await db_session.execute(select(Draft).where(Draft.is_current.is_(True))))
            .scalars()
            .all()
        )
        == 2
    )


async def test_an_unknown_origin_or_action_is_rejected(db_session):
    q, _ = await run(db_session)
    with pytest.raises(ValueError):
        await create_draft_version(
            db_session, q.question_id, origin="magic", fields={"reply_text": ""}
        )
    with pytest.raises(ValueError):
        await add_action(db_session, q.question_id, "delete", "me")


async def test_actions_are_listed_in_order_with_actor_and_round(db_session):
    q, outcome = await run(db_session)
    await save_outcome(db_session, outcome)
    t = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    await add_action(
        db_session, q.question_id, "refine", "user-7", detail="shorter", round_=1, now=t
    )
    await add_action(db_session, q.question_id, "approve", "user-7", now=t + timedelta(minutes=1))
    got = await list_actions(db_session, q.question_id)
    assert [(a.action, a.actor, a.round, a.acted_at) for a in got] == [
        ("refine", "user-7", 1, t),
        ("approve", "user-7", 0, t + timedelta(minutes=1)),
    ]


# ── Claiming and the queue ────────────────────────────────────────────────────


async def test_a_question_is_claimed_once(db_session):
    q = await make_question(db_session)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert await claim_for_processing(db_session, q.question_id, now=now) is True
    assert await claim_for_processing(db_session, q.question_id) is False
    row = await db_session.get(Question, q.question_id)
    assert (row.status, row.processing_started_at) == ("processing", now)
    assert await claim_for_processing(db_session, "no-such-question") is False


async def test_set_status_validates(db_session):
    q = await make_question(db_session)
    await set_status(db_session, q.question_id, "closed")
    assert (await db_session.get(Question, q.question_id)).status == "closed"
    with pytest.raises(ValueError):
        await set_status(db_session, q.question_id, "done")


async def test_the_queue_lists_waiting_questions_most_urgent_first(db_session):
    results = {}
    for name, prio in (("low", "P3"), ("high", "P1"), ("mid", "P2")):
        q = await make_question(db_session, f"question {name}")
        ctl = Controller(
            Stub(ANSWERED), Stub(pattern()), OutScan(), composer=Composer(prio),
            reviewer=Rev(ReviewResult("pass")), agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
        )  # fmt: skip
        await save_outcome(db_session, await ctl.process(q))
        results[name] = q.question_id
    await make_question(db_session, "still pending")  # not in the queue
    items = await list_queue(db_session)
    assert [i.priority for i in items] == ["P1", "P2", "P3"]
    assert [i.question_id for i in items] == [results["high"], results["mid"], results["low"]]
    top = items[0]
    assert (top.status, top.version, top.draft_type, top.team, top.reviewer_status, top.approval_status) == (
        "drafted", 1, "answer", "Support · Fees", "pass", "pending",
    )  # fmt: skip
    assert top.cluster_key == "fees_charges:exit_load" and top.compliance_flags == ()


async def test_the_queue_filters_by_status_and_respects_the_limit(db_session):
    for _ in range(3):
        q, outcome = await run(db_session)
        await save_outcome(db_session, outcome)
    q4, o4 = await run(db_session, facts=FACTS_DOWN)
    await save_outcome(db_session, o4)
    assert len(await list_queue(db_session, limit=2)) == 2
    humans = await list_queue(db_session, ("needs_human",))
    assert [i.question_id for i in humans] == [q4.question_id] and humans[
        0
    ].draft_type == "needs_human"
    assert await list_queue(db_session, ("closed",)) == []


async def test_a_queue_item_carries_incomplete_checks_and_flags(db_session):
    q, outcome = await run(
        db_session,
        inbound=flagged("returns"),
        reviewer=Rev(ReviewResult("unavailable", reason="x")),
    )
    await save_outcome(db_session, outcome)
    (item,) = await list_queue(db_session)
    assert item.incomplete_checks == ("reviewer_unavailable",) and item.compliance_flags == (
        "returns",
    )


async def test_intake_records_the_session_id_and_none_by_default(db_session):
    a = await make_question(db_session, "one", session_id="abc")
    b = await make_question(db_session, "two")
    assert (await db_session.get(Question, a.question_id)).session_id == "abc"
    assert (await db_session.get(Question, b.question_id)).session_id is None


# ── The cluster event (task 4.1) ──────────────────────────────────────────────


async def test_saving_an_outcome_logs_one_cluster_event_with_the_pattern_key(db_session):
    from src.core.db import QuestionClusterEvent

    q, outcome = await run(db_session)
    await save_outcome(db_session, outcome)
    await save_outcome(db_session, outcome)  # a re-run after a crash must not log a second event
    events = (await db_session.execute(select(QuestionClusterEvent))).scalars().all()
    assert [(e.question_id, e.session_id, e.cluster_key, e.counted) for e in events] == [
        (q.question_id, "sess-1", "fees_charges:exit_load", True)
    ]


async def test_a_refused_question_is_still_logged(db_session):
    from src.core.db import QuestionClusterEvent

    q, outcome = await run(db_session, inbound=flagged("advice"))
    await save_outcome(db_session, outcome)
    event = (await db_session.execute(select(QuestionClusterEvent))).scalar_one()
    assert event.question_id == q.question_id
