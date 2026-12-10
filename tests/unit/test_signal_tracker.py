"""Question cluster tracker (task 4.1): which questions log an event, and the 10-minute de-duplication."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.core.clock import FrozenClock
from src.core.db import Question, QuestionClusterEvent
from src.core.taxonomy import taxonomy
from src.response_loop.signal_tracker import record_cluster_event, usable_key

KEY = "fees_charges:exit_load"
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def pat(key=KEY, classification="recurring"):
    return SimpleNamespace(cluster_key=key, classification=classification)


async def make_question(session, session_id="s1", qid=None):
    q = Question(text_redacted="Why was I charged an exit load?", session_id=session_id)
    if qid:
        q.question_id = qid
    session.add(q)
    await session.flush()
    return q


async def events(session):
    rows = await session.execute(
        select(QuestionClusterEvent).order_by(QuestionClusterEvent.occurred_at)
    )
    return list(rows.scalars())


# ── which questions log an event ─────────────────────────────────────────────


@pytest.mark.parametrize("classification", ["recurring", "rising", "one-off", "insufficient_data"])
def test_counted_and_history_poor_results_have_a_usable_key(classification):
    assert usable_key(pat(classification=classification)) == KEY


@pytest.mark.parametrize(
    "p",
    [
        pat(key="other:general", classification="not_applicable"),
        pat(key="generic_feedback:praise", classification="not_applicable"),
        pat(key=None, classification="unavailable"),
        pat(key=KEY, classification="unavailable"),
        pat(key=None, classification="insufficient_data"),
        pat(key="nonsense:key"),
        pat(key="other:general", classification="insufficient_data"),  # a non-reportable theme
    ],
)
def test_no_usable_key(p):
    assert usable_key(p) is None


def test_every_reportable_taxonomy_key_is_usable_and_no_catch_all_is():
    for key in taxonomy.cluster_keys:
        theme = key.split(":")[0]
        assert (usable_key(pat(key=key)) == key) is taxonomy.themes[theme].reportable


@pytest.mark.asyncio
async def test_no_key_adds_no_row(db_session):
    q = await make_question(db_session)
    assert (
        await record_cluster_event(
            db_session,
            q,
            pat(key="other:general", classification="not_applicable"),
            clock=FrozenClock(T0),
        )
        is None
    )
    assert await events(db_session) == []


@pytest.mark.asyncio
async def test_event_holds_ids_key_version_and_time_only(db_session):
    q = await make_question(db_session)
    ev = await record_cluster_event(db_session, q, pat(), clock=FrozenClock(T0))
    await db_session.commit()
    assert (ev.question_id, ev.session_id, ev.cluster_key) == (q.question_id, "s1", KEY)
    assert ev.taxonomy_version == taxonomy.version
    assert ev.occurred_at == T0 and ev.counted is True
    assert not hasattr(ev, "text_redacted")


@pytest.mark.asyncio
async def test_refused_and_needs_human_questions_still_log(db_session):
    # The tracker sees only the Pattern result, so a question the Controller refused is logged like any other.
    q = await make_question(db_session)
    q.status = "needs_human"
    assert await record_cluster_event(
        db_session, q, pat(classification="insufficient_data"), clock=FrozenClock(T0)
    )


# ── de-duplication ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_same_session_and_key_within_ten_minutes_counts_once(db_session):
    clock = FrozenClock(T0)
    first = await record_cluster_event(
        db_session, await make_question(db_session), pat(), clock=clock
    )
    await db_session.commit()
    clock.advance(timedelta(minutes=9, seconds=59))
    second = await record_cluster_event(
        db_session, await make_question(db_session), pat(), clock=clock
    )
    await db_session.commit()
    assert (first.counted, second.counted) == (True, False)
    assert len(await events(db_session)) == 2  # the audit trail keeps both


@pytest.mark.asyncio
async def test_exactly_ten_minutes_later_counts_again(db_session):
    clock = FrozenClock(T0)
    await record_cluster_event(db_session, await make_question(db_session), pat(), clock=clock)
    await db_session.commit()
    clock.advance(timedelta(minutes=10))
    ev = await record_cluster_event(db_session, await make_question(db_session), pat(), clock=clock)
    assert ev.counted is True


@pytest.mark.asyncio
async def test_a_dropped_duplicate_does_not_extend_the_window(db_session):
    clock = FrozenClock(T0)
    await record_cluster_event(db_session, await make_question(db_session), pat(), clock=clock)
    await db_session.commit()
    clock.advance(timedelta(minutes=6))
    dup = await record_cluster_event(
        db_session, await make_question(db_session), pat(), clock=clock
    )
    await db_session.commit()
    clock.advance(timedelta(minutes=5))  # 11 minutes after the counted one, 5 after the duplicate
    third = await record_cluster_event(
        db_session, await make_question(db_session), pat(), clock=clock
    )
    assert (dup.counted, third.counted) == (False, True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("other_session", "other_key"),
    [("s2", KEY), ("s1", "fees_charges:brokerage")],
)
async def test_a_different_session_or_key_counts(db_session, other_session, other_key):
    clock = FrozenClock(T0)
    await record_cluster_event(db_session, await make_question(db_session), pat(), clock=clock)
    await db_session.commit()
    ev = await record_cluster_event(
        db_session,
        await make_question(db_session, session_id=other_session),
        pat(key=other_key),
        clock=clock,
    )
    assert ev.counted is True


@pytest.mark.asyncio
async def test_questions_without_a_session_always_count(db_session):
    clock = FrozenClock(T0)
    evs = []
    for _ in range(2):
        q = await make_question(db_session, session_id=None)
        evs.append(await record_cluster_event(db_session, q, pat(), clock=clock))
        await db_session.commit()
    assert [e.counted for e in evs] == [True, True]


@pytest.mark.asyncio
async def test_saving_the_same_question_again_logs_one_event(db_session):
    q = await make_question(db_session)
    a = await record_cluster_event(db_session, q, pat(), clock=FrozenClock(T0))
    await db_session.commit()
    b = await record_cluster_event(db_session, q, pat(), clock=FrozenClock(T0 + timedelta(hours=1)))
    assert a.event_id == b.event_id and len(await events(db_session)) == 1
