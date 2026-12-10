"""Threshold detector (task 4.2): opens a SUPPORT_SIGNAL at 5 events in a sliding 7 days, one open row per key."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.core.clock import FrozenClock
from src.core.db import Question, SupportSignal
from src.response_loop.signal_tracker import (
    SignalConfig,
    load_signal_config,
    record_cluster_event,
    update_signal,
)

KEY = "fees_charges:exit_load"
KEY2 = "account_money:withdrawals"
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
CFG = SignalConfig(threshold=5, window_days=7)


def pat(key=KEY):
    return SimpleNamespace(cluster_key=key, classification="recurring")


async def ask(session, clock, key=KEY, session_id=None):
    """One question at the clock's time (a new session each time unless one is given, so none is deduped)."""
    q = Question(
        text_redacted="q", session_id=session_id or f"s-{id(object())}-{clock.now().timestamp()}"
    )
    session.add(q)
    await session.flush()
    ev = await record_cluster_event(session, q, pat(key), clock=clock)
    sig = await update_signal(session, ev, clock=clock, cfg=CFG)
    await session.commit()
    return ev, sig


async def signals(session):
    return list((await session.execute(select(SupportSignal))).scalars())


async def burst(session, clock, n, key=KEY, gap=timedelta(minutes=1)):
    out = None
    for _ in range(n):
        out = await ask(session, clock, key)
        clock.advance(gap)
    return out


def test_the_defaults_are_five_in_seven_days():
    assert load_signal_config() == SignalConfig(version=1, threshold=5, window_days=7)


# ── opening ──────────────────────────────────────────────────────────────────


async def test_four_events_open_nothing_and_the_fifth_opens_a_signal(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 4)
    assert await signals(db_session) == []
    _, sig = await ask(db_session, clock)
    assert (sig.cluster_key, sig.occurrence_count, sig.consumed) == (KEY, 5, False)
    assert sig.question_cluster_label == KEY and sig.taxonomy_version >= 1
    assert sig.window_end == clock.now() and sig.window_start == clock.now() - timedelta(days=7)


async def test_a_sixth_event_raises_the_same_row_not_a_new_one(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 5)
    await burst(db_session, clock, 2)
    [sig] = await signals(db_session)
    assert sig.occurrence_count == 7


async def test_two_keys_crossing_together_both_open(db_session):
    clock = FrozenClock(T0)
    for _ in range(5):
        await ask(db_session, clock, KEY)
        await ask(db_session, clock, KEY2)
        clock.advance(timedelta(minutes=1))
    assert sorted(s.cluster_key for s in await signals(db_session)) == sorted([KEY, KEY2])


async def test_a_repeat_from_the_same_session_is_not_counted(db_session):
    clock = FrozenClock(T0)
    for _ in range(5):  # one session asking five times inside ten minutes counts once
        await ask(db_session, clock, session_id="same")
        clock.advance(timedelta(minutes=1))
    assert await signals(db_session) == []


# ── the sliding window (edge-case 4.1) ───────────────────────────────────────


async def test_the_fifth_event_a_minute_past_seven_days_of_the_first_opens_nothing(db_session):
    clock = FrozenClock(T0)
    await ask(db_session, clock)
    clock.advance(timedelta(days=3))
    await burst(db_session, clock, 3, gap=timedelta(hours=1))
    clock.advance(timedelta(days=4) - timedelta(hours=3) + timedelta(minutes=1))
    assert clock.now() - T0 == timedelta(days=7, minutes=1)
    _, sig = await ask(db_session, clock)  # the first event is now 7 days and 1 minute old
    assert sig is None and await signals(db_session) == []


async def test_an_event_exactly_seven_days_old_still_counts(db_session):
    clock = FrozenClock(T0)
    await ask(db_session, clock)
    clock.advance(timedelta(days=3))
    await burst(db_session, clock, 3, gap=timedelta(hours=1))
    clock.advance(timedelta(days=4) - timedelta(hours=3))
    assert clock.now() - T0 == timedelta(days=7)
    _, sig = await ask(db_session, clock)
    assert sig is not None and sig.occurrence_count == 5


# ── the peak survives (edge-case 4.2) ────────────────────────────────────────


async def test_the_peak_count_is_kept_after_the_window_slides_below_five(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 6)
    clock.advance(timedelta(days=9))  # everything above has left the window
    ev, sig = await ask(db_session, clock)
    [row] = await signals(db_session)
    assert (row.occurrence_count, row.consumed) == (6, False)
    assert sig is row  # one event in the window: the open row is returned unchanged
    assert row.window_end < clock.now()  # the window is still the peak's, not today's


async def test_a_later_higher_count_replaces_the_peak_and_its_window(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 5)
    clock.advance(timedelta(days=1))
    await burst(db_session, clock, 3)
    [row] = await signals(db_session)
    assert row.occurrence_count == 8 and row.window_end == clock.now() - timedelta(minutes=1)


# ── one open row per key and version ─────────────────────────────────────────


async def test_the_database_allows_only_one_open_signal_per_key_and_version(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 5)
    db_session.add(
        SupportSignal(
            question_cluster_label=KEY,
            cluster_key=KEY,
            taxonomy_version=(await signals(db_session))[0].taxonomy_version,
            occurrence_count=9,
            window_start=T0,
            window_end=T0,
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_a_consumed_signal_is_not_reopened_by_the_events_it_reported(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 5)
    [sig] = await signals(db_session)
    sig.consumed = True  # what the pulse does (task 4.3)
    await db_session.commit()
    _, again = await ask(db_session, clock)  # a sixth question after the pulse: 1 new event, not 6
    assert again is None and len(await signals(db_session)) == 1
    await burst(db_session, clock, 4)  # five new events since the pulse: a new open signal
    new = [s for s in await signals(db_session) if not s.consumed]
    assert len(new) == 1 and new[0].occurrence_count == 5


async def test_events_of_another_taxonomy_version_do_not_count(db_session):
    clock = FrozenClock(T0)
    await burst(db_session, clock, 4)
    from src.core.db import QuestionClusterEvent

    for ev in (await db_session.execute(select(QuestionClusterEvent))).scalars():
        ev.taxonomy_version = 1
    await db_session.commit()
    _, sig = await ask(db_session, clock)  # a fifth event, but only one is of the current version
    assert sig is None


async def test_no_event_means_no_change(db_session):
    assert await update_signal(db_session, None, clock=FrozenClock(T0), cfg=CFG) is None
