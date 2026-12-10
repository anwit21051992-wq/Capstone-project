"""End to end, Support to Product (task 4.9): the same question five times in seven days (backdated through
the injectable clock) opens a signal, and the next weekly pulse reports it with its count and window."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from src.core.clock import FrozenClock
from src.core.db import Pulse, Question, QuestionClusterEvent, SupportSignal
from src.response_loop.signal_tracker import record_cluster_event, update_signal
from tests.unit.test_pulse_generator import END, three_themes
from tests.unit.test_signal_threshold import CFG, pat
from tests.unit.test_weekly_pipeline import add_ingestion, build

KEY = "fees_charges:exit_load"
SECRET = "ZZ-SECRET-QUESTION-TEXT"


async def ask_at(session, when, n):
    """One redacted question in its own session, handled at *when* (the clock is moved back, not the data)."""
    clock = FrozenClock(when)
    q = Question(text_redacted=f"{SECRET} {n}", session_id=f"sess-{n}")
    session.add(q)
    await session.flush()
    ev = await record_cluster_event(session, q, pat(KEY), clock=clock)
    sig = await update_signal(session, ev, clock=clock, cfg=CFG)
    await session.commit()
    return sig


async def seed(session, days=(6, 5, 4, 3, 2)):
    sig = None
    for n, d in enumerate(days):
        sig = await ask_at(session, END - timedelta(days=d), n)
    return sig


async def week(session):
    result, _ = await three_themes(session)
    await add_ingestion(session)
    await session.commit()
    return result


async def test_five_questions_in_seven_days_reach_the_next_pulse_with_count_and_window(db_session):
    result = await week(db_session)
    sig = await seed(db_session)
    assert sig is not None and sig.occurrence_count == 5
    start, end = sig.window_start, sig.window_end

    pipe, docs, gmail = build(result)
    r = await pipe.run(db_session)

    assert r.outcome == "published"
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" in pulse.content and f"{KEY}: 5 questions" in pulse.content
    line = next(x for x in pulse.content.splitlines() if x.startswith(KEY))
    assert " to " in line and line.count(":") >= 1  # the count, then the window start to end
    row = (await db_session.execute(select(SupportSignal))).scalar_one()
    await db_session.refresh(row)
    assert (row.consumed, row.target_pulse_id) == (True, pulse.pulse_id)
    assert (row.window_start, row.window_end) == (start, end)
    # What leaves the system carries the key, count and window, never a question's text.
    ((_, dargs),) = docs.calls
    assert KEY in dargs["content"] and SECRET not in dargs["content"]
    assert SECRET not in repr(gmail.calls) and SECRET not in pulse.content


async def test_four_questions_report_nothing(db_session):
    result = await week(db_session)
    await seed(db_session, days=(6, 5, 4, 3))
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" not in pulse.content
    assert (await db_session.execute(select(SupportSignal))).first() is None


async def test_five_questions_spread_over_more_than_seven_days_open_nothing(db_session):
    result = await week(db_session)
    await seed(db_session, days=(20, 15, 10, 4, 2))
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" not in pulse.content


async def test_the_signal_is_reported_once_and_nothing_is_left_open_for_the_next_pulse(db_session):
    from src.weekly_loop.support_signals import open_signals

    result = await week(db_session)
    await seed(db_session)
    pipe, _, _ = build(result)
    assert (await pipe.run(db_session)).outcome == "published"
    assert not await open_signals(db_session, 2)


async def test_a_signal_still_reports_its_count_after_the_window_moves_on(db_session):
    # Edge case: the count falls below 5 as old events age out, but the opened row keeps its peak.
    result = await week(db_session)
    await seed(db_session)
    await ask_at(db_session, END + timedelta(days=9), 99)  # a lone, later question
    row = (await db_session.execute(select(SupportSignal))).scalar_one()
    assert row.occurrence_count >= 5 and row.consumed is False
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert f"{KEY}: " in pulse.content
    assert len((await db_session.execute(select(QuestionClusterEvent))).scalars().all()) == 6
