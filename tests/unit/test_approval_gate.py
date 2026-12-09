"""Human approval gate (task 3.15): version check, one approval per reply, edits re-run code checks, action log."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from src.core.db import ActionLog, Draft, Question
from src.core.registry import SourceRegistry
from src.response_loop.approval import (
    MAX_EDIT_CHARS,
    ApprovalGate,
    GateError,
    text_hash,
)
from src.response_loop.intake import QuestionIntake
from src.response_loop.store import (
    create_draft_version,
    current_draft,
    draft_history,
    list_actions,
    set_status,
)

REG = SourceRegistry()
URL = REG.get_scheme("hdfc-mid-cap").source_url
AMFI = REG.amfi_education_link()
GOOD = f"The exit load of HDFC Mid Cap is 1% if redeemed within 1 year.\n\nSource: {URL} (last checked 01 Dec 2026)"
SNAP = json.dumps(
    {
        "source_url": URL,
        "last_checked": "2026-12-01",
        "chunks": [{"chunk_id": "c1", "content_hash": "h1"}],
    }
)
WHEN = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


async def seed(
    session,
    *,
    text=GOOD,
    kind="answer",
    reviewer_status="pass",
    status="drafted",
    refinement_round=0,
):
    q = await QuestionIntake().accept(session, "What is the exit load of HDFC Mid Cap?")
    await set_status(session, q.question_id, status)
    d = await create_draft_version(
        session, q.question_id, origin="composed",
        fields=dict(
            reply_text=text, draft_type=kind, citation_url=URL, last_checked=date(2026, 12, 1),
            citation_snapshot=SNAP, routing_team="Support", routing_priority="P2", routing_reason="note",
            reviewer_status=reviewer_status, refinement_round=refinement_round, approval_status="pending",
        ),
    )  # fmt: skip
    return q.question_id, d


gate = ApprovalGate()


# ── Approve ───────────────────────────────────────────────────────────────────


async def test_approve_stores_actor_time_and_the_hash_of_the_exact_text_and_closes(db_session):
    qid, d = await seed(db_session)
    res = await gate.approve(db_session, qid, version=1, actor="user-7", now=WHEN)
    row = await current_draft(db_session, qid)
    assert (row.approval_status, row.approved_by, row.approved_at) == ("approved", "user-7", WHEN)
    assert row.approved_text_hash == text_hash(GOOD) and res.action == "approve"
    assert (await db_session.get(Question, qid)).status == "closed"
    (act,) = await list_actions(db_session, qid)
    assert (act.action, act.actor, act.draft_id, act.acted_at) == (
        "approve",
        "user-7",
        d.draft_id,
        WHEN,
    )


async def test_one_approval_is_one_reply_a_second_is_refused(db_session):
    qid, _ = await seed(db_session)
    await gate.approve(db_session, qid, version=1, actor="a")
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor="b")
    assert (exc.value.code, exc.value.status_code) == ("already_actioned", 409)
    assert len(await list_actions(db_session, qid)) == 1


async def test_a_stale_version_is_a_409_and_changes_nothing(db_session):
    qid, _ = await seed(db_session)
    await gate.edit(db_session, qid, version=1, actor="a", text=GOOD.replace("1%", "1.0%"))
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor="a")  # version 1 is no longer current
    assert (exc.value.code, exc.value.status_code) == ("stale_version", 409)
    assert (await current_draft(db_session, qid)).approval_status == "pending"


async def test_concurrent_approvals_from_two_sessions_only_one_wins(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.core.db import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s0:
        qid, _ = await seed(s0)

    async def attempt(actor):
        async with maker() as s:
            return await gate.approve(s, qid, version=1, actor=actor)

    results = await asyncio.gather(attempt("a"), attempt("b"), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, Exception)]
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1 and all(isinstance(e, GateError) and e.status_code == 409 for e in errors)
    async with maker() as s:
        approved = (
            (await s.execute(select(Draft).where(Draft.approval_status == "approved")))
            .scalars()
            .all()
        )
        assert len(approved) == 1
        assert len(await list_actions(s, qid)) == 1
    await engine.dispose()


@pytest.mark.parametrize("status", ["flagged", "hard_fail"])
async def test_a_flagged_or_failed_draft_cannot_be_approved(db_session, status):
    qid, _ = await seed(db_session, reviewer_status=status)
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor="a")
    assert exc.value.code == "unsendable" and exc.value.status_code == 422


async def test_a_needs_human_draft_with_no_text_cannot_be_approved(db_session):
    qid, _ = await seed(
        db_session, text="", kind="needs_human", reviewer_status="pending", status="needs_human"
    )
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor="a")
    assert exc.value.code == "no_reply"


async def test_approval_reruns_the_code_checks_on_the_stored_text(db_session):
    bad = GOOD + " You should stay invested."
    qid, _ = await seed(db_session, text=bad)  # marked pass, but the text itself fails
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor="a")
    assert exc.value.code == "unsendable" and "advice_language" in exc.value.detail


async def test_an_incomplete_check_draft_may_be_approved_by_a_person(db_session):
    qid, _ = await seed(db_session, reviewer_status="unavailable")
    assert (
        await gate.approve(db_session, qid, version=1, actor="a")
    ).draft.approval_status == "approved"


@pytest.mark.parametrize("actor", ["", "   ", None])
async def test_an_actor_is_required(db_session, actor):
    qid, _ = await seed(db_session)
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=1, actor=actor)
    assert exc.value.code == "invalid"


async def test_unknown_question_is_404(db_session):
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, "nope", version=1, actor="a")
    assert exc.value.status_code == 404


async def test_a_pending_question_with_no_draft_is_not_found(db_session):
    q = await QuestionIntake().accept(db_session, "What is the exit load?")
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, q.question_id, version=1, actor="a")
    assert exc.value.code == "not_found"


# ── Edit ──────────────────────────────────────────────────────────────────────


async def test_an_edit_is_a_new_version_the_old_one_is_kept_and_marked_edited(db_session):
    qid, first = await seed(db_session)
    new_text = GOOD.replace("1%", "1.0%")
    res = await gate.edit(db_session, qid, version=1, actor="user-7", text=new_text, now=WHEN)
    assert res.failures == () and res.draft.version == 2 and res.draft.origin == "human_edit"
    assert (res.draft.reviewer_status, res.draft.composer_source, res.draft.approval_status) == (
        "pass",
        "human",
        "pending",
    )
    history = await draft_history(db_session, qid)
    assert [(d.version, d.is_current, d.approval_status) for d in history] == [
        (1, False, "edited"),
        (2, True, "pending"),
    ]
    assert history[0].reply_text == GOOD and history[1].parent_draft_id == first.draft_id
    assert (
        history[1].citation_snapshot == SNAP and history[1].routing_team == "Support"
    )  # inherited
    (act,) = await list_actions(db_session, qid)
    assert (act.action, act.actor, act.detail) == ("edit", "user-7", "from_version=1")
    assert (await db_session.get(Question, qid)).status == "drafted"  # still waiting


async def test_an_edited_version_can_then_be_approved_and_binds_to_the_edited_text(db_session):
    qid, _ = await seed(db_session)
    new_text = GOOD.replace("1%", "1.0%")
    await gate.edit(db_session, qid, version=1, actor="a", text=new_text)
    await gate.approve(db_session, qid, version=2, actor="b")
    row = await current_draft(db_session, qid)
    assert row.approved_text_hash == text_hash(new_text) != text_hash(GOOD)
    assert [a.action for a in await list_actions(db_session, qid)] == ["edit", "approve"]


@pytest.mark.parametrize(
    ("text", "failure"),
    [
        ("One. Two. Three. Four.\n\nSource: {url} (last checked 01 Dec 2026)", "over_cap"),
        ("Fine.\n\nSource: https://evil.example.com/x (last checked 01 Dec 2026)", "bad_citation"),
        ("Fine.", "bad_citation"),
        ("Fine. Call 9876543210.\n\nSource: {url} (last checked 01 Dec 2026)", "pii"),
        (
            "Fine. You should stay invested.\n\nSource: {url} (last checked 01 Dec 2026)",
            "advice_language",
        ),
        ("Fine. It gave 18% returns.\n\nSource: {url} (last checked 01 Dec 2026)", "return_figure"),
    ],
)
async def test_an_edit_that_fails_a_code_check_is_saved_but_cannot_be_approved(
    db_session, text, failure
):
    qid, _ = await seed(db_session)
    res = await gate.edit(db_session, qid, version=1, actor="a", text=text.format(url=URL))
    assert failure in res.failures and res.draft.reviewer_status == "hard_fail"
    assert failure in res.draft.reviewer_flags
    with pytest.raises(GateError) as exc:
        await gate.approve(db_session, qid, version=2, actor="a")
    assert exc.value.code == "unsendable"
    assert (await draft_history(db_session, qid))[1].version == 2  # the failed edit is in the trail


async def test_a_failed_edit_can_be_fixed_by_a_further_edit(db_session):
    qid, _ = await seed(db_session)
    await gate.edit(db_session, qid, version=1, actor="a", text="Fine.")
    res = await gate.edit(db_session, qid, version=2, actor="a", text=GOOD)
    assert res.failures == () and res.draft.version == 3
    await gate.approve(db_session, qid, version=3, actor="a")


@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_EDIT_CHARS + 1)])
async def test_an_empty_or_huge_edit_is_refused(db_session, text):
    qid, _ = await seed(db_session)
    with pytest.raises(GateError) as exc:
        await gate.edit(db_session, qid, version=1, actor="a", text=text)
    assert exc.value.code == "invalid" and len(await draft_history(db_session, qid)) == 1


async def test_a_stale_edit_is_a_409(db_session):
    qid, _ = await seed(db_session)
    await gate.edit(db_session, qid, version=1, actor="a", text=GOOD)
    with pytest.raises(GateError) as exc:
        await gate.edit(db_session, qid, version=1, actor="b", text=GOOD)
    assert exc.value.code == "stale_version"
    assert len(await draft_history(db_session, qid)) == 2


async def test_a_person_can_answer_a_needs_human_question_by_choosing_a_type(db_session):
    qid, _ = await seed(
        db_session, text="", kind="needs_human", reviewer_status="pending", status="needs_human"
    )
    with pytest.raises(GateError) as exc:
        await gate.edit(db_session, qid, version=1, actor="a", text="Which fund do you mean?")
    assert exc.value.code == "invalid"  # no type chosen
    res = await gate.edit(
        db_session, qid, version=1, actor="a", text="Which fund do you mean?", draft_type="clarify"
    )
    assert res.failures == ()
    await gate.approve(db_session, qid, version=2, actor="a")
    assert (await db_session.get(Question, qid)).status == "closed"


async def test_a_human_answer_with_a_fact_needs_a_snapshot_so_it_cannot_be_approved(db_session):
    qid, _ = await seed(
        db_session, text="", kind="needs_human", reviewer_status="pending", status="needs_human"
    )
    # a needs_human draft here has a snapshot only because the seed gave one; remove it as the Controller would
    d = await current_draft(db_session, qid)
    d.citation_snapshot = None
    d.last_checked = None
    await db_session.commit()
    res = await gate.edit(db_session, qid, version=1, actor="a", text=GOOD, draft_type="answer")
    assert "bad_citation" in res.failures


# ── Reject ────────────────────────────────────────────────────────────────────


async def test_reject_closes_the_question_and_logs_the_reason_code(db_session):
    qid, _ = await seed(db_session)
    res = await gate.reject(
        db_session, qid, version=1, actor="user-7", reason_code="wrong_answer", now=WHEN
    )
    assert res.draft.approval_status == "rejected" and res.draft.approved_by is None
    assert (await db_session.get(Question, qid)).status == "closed"
    (act,) = await list_actions(db_session, qid)
    assert (act.action, act.actor, act.detail) == ("reject", "user-7", "reason=wrong_answer")


async def test_a_flagged_draft_can_be_rejected(db_session):
    qid, _ = await seed(db_session, reviewer_status="flagged")
    assert (
        await gate.reject(db_session, qid, version=1, actor="a")
    ).draft.approval_status == "rejected"


async def test_reject_after_approve_is_refused_and_so_is_approve_after_reject(db_session):
    qid, _ = await seed(db_session)
    await gate.reject(db_session, qid, version=1, actor="a")
    for call in (
        gate.approve(db_session, qid, version=1, actor="a"),
        gate.reject(db_session, qid, version=1, actor="a"),
    ):
        with pytest.raises(GateError) as exc:
            await call
        assert exc.value.code == "already_actioned"


async def test_an_unknown_reason_code_is_refused(db_session):
    qid, _ = await seed(db_session)
    with pytest.raises(GateError):
        await gate.reject(db_session, qid, version=1, actor="a", reason_code="because I said so")


# ── Refine ────────────────────────────────────────────────────────────────────


class FakeRefiner:
    def __init__(self):
        self.calls = []

    async def refine(self, session, question_id, draft, feedback, round_):
        self.calls.append((draft.version, feedback, round_))
        return await create_draft_version(
            session, question_id, origin="refinement", expected_parent=draft.draft_id,
            fields=dict(reply_text=draft.reply_text, draft_type=draft.draft_type, refinement_round=round_, approval_status="pending"),
        )  # fmt: skip


async def test_refine_without_the_refinement_logic_is_refused_not_ignored(db_session):
    qid, _ = await seed(db_session)
    with pytest.raises(GateError) as exc:
        await gate.refine(db_session, qid, version=1, actor="a", feedback="shorter")
    assert (exc.value.code, exc.value.status_code) == ("refinement_unavailable", 501)
    assert await list_actions(db_session, qid) == []


async def test_refine_makes_a_new_version_and_logs_only_the_feedback_length(db_session):
    qid, _ = await seed(db_session)
    refiner = FakeRefiner()
    res = await ApprovalGate(refiner=refiner).refine(
        db_session, qid, version=1, actor="user-7", feedback="make it shorter", now=WHEN
    )
    assert (
        res.draft.version == 2
        and res.draft.origin == "refinement"
        and refiner.calls == [(1, "make it shorter", 1)]
    )
    (act,) = await list_actions(db_session, qid)
    assert (act.action, act.actor, act.round, act.detail) == (
        "refine",
        "user-7",
        1,
        "feedback_chars=15",
    )
    assert "shorter" not in (act.detail or "")


async def test_the_sixth_refinement_round_is_refused(db_session):
    qid, _ = await seed(db_session, refinement_round=5)
    g = ApprovalGate(refiner=FakeRefiner())
    with pytest.raises(GateError) as exc:
        await g.refine(db_session, qid, version=1, actor="a", feedback="again")
    assert exc.value.code == "cap_reached" and "edit the reply by hand" in exc.value.detail
    qid2, _ = await seed(db_session, refinement_round=4)
    assert (
        await g.refine(db_session, qid2, version=1, actor="a", feedback="again")
    ).draft.refinement_round == 5


async def test_refine_needs_feedback_and_the_current_version(db_session):
    qid, _ = await seed(db_session)
    g = ApprovalGate(refiner=FakeRefiner())
    with pytest.raises(GateError) as exc:
        await g.refine(db_session, qid, version=1, actor="a", feedback="  ")
    assert exc.value.code == "invalid"
    with pytest.raises(GateError) as exc:
        await g.refine(db_session, qid, version=7, actor="a", feedback="x")
    assert exc.value.code == "stale_version"


# ── Trail and privacy ─────────────────────────────────────────────────────────


async def test_the_whole_trail_shows_who_did_what_in_order(db_session):
    qid, _ = await seed(db_session)
    await gate.edit(db_session, qid, version=1, actor="agent-1", text=GOOD.replace("1%", "1.0%"))
    await gate.approve(db_session, qid, version=2, actor="lead-2")
    rows = (
        (await db_session.execute(select(ActionLog).where(ActionLog.question_id == qid)))
        .scalars()
        .all()
    )
    assert sorted((a.action, a.actor) for a in rows) == [("approve", "lead-2"), ("edit", "agent-1")]
    assert all(a.acted_at is not None for a in rows)


async def test_logs_never_carry_the_reply_text(db_session):
    import structlog

    qid, _ = await seed(db_session)
    with structlog.testing.capture_logs() as logs:
        await gate.edit(db_session, qid, version=1, actor="a", text="SECRET-REPLY-TEXT 9876543210")
    assert "SECRET-REPLY" not in repr(logs)
