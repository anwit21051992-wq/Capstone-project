"""Support-signal traceability (task 4.4): the redacted questions behind each signal, in the app only."""

from __future__ import annotations

from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.clock import FrozenClock
from src.core.db import Pulse, Question, SupportSignal, SupportSignalEvent
from src.interface.api import create_app
from src.response_loop.signal_trace import pulse_signals
from src.response_loop.signal_tracker import record_cluster_event, update_signal
from src.weekly_loop.support_signals import consume_signals, open_signals
from tests.unit.test_signal_threshold import CFG, KEY, KEY2, T0, pat

TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def ask(session, clock, text, key=KEY, cfg=CFG):
    q = Question(text_redacted=text, session_id=f"s-{text}")
    session.add(q)
    await session.flush()
    ev = await record_cluster_event(session, q, pat(key), clock=clock)
    await update_signal(session, ev, clock=clock, cfg=cfg)
    await session.commit()
    return q


async def open_one(session, clock, n=5, key=KEY, prefix="why was I charged exit load"):
    qs = []
    for i in range(n):
        qs.append(await ask(session, clock, f"{prefix} {i}", key))
        clock.advance(timedelta(minutes=1))
    return qs


async def publish(session, pulse_id="p1", status="published", version=2):
    session.add(
        Pulse(pulse_id=pulse_id, status=status, taxonomy_version=version, content="x", word_count=1)
    )
    await session.flush()
    reported = await open_signals(session, version)
    if status != "preview":
        await consume_signals(session, pulse_id, reported)
    await session.commit()
    return reported


# ── links follow the peak ─────────────────────────────────────────────────────


async def test_a_signal_links_exactly_the_events_behind_its_count(db_session):
    clock = FrozenClock(T0)
    qs = await open_one(db_session, clock)
    [sig] = (await db_session.execute(select(SupportSignal))).scalars().all()
    links = (await db_session.execute(select(SupportSignalEvent))).scalars().all()
    assert sig.occurrence_count == 5 == len(links)
    await ask(db_session, clock, "a sixth question")
    links = (await db_session.execute(select(SupportSignalEvent))).scalars().all()
    assert len(links) == 6  # rewritten for the new peak, not appended to the old set
    assert len({(link.signal_id, link.event_id) for link in links}) == 6 and qs


async def test_a_lower_count_later_keeps_the_links_of_the_peak(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock, n=6)
    clock.advance(timedelta(days=9))
    await ask(db_session, clock, "one lonely question later")  # the window slid below 5
    [sig] = (await db_session.execute(select(SupportSignal))).scalars().all()
    links = (await db_session.execute(select(SupportSignalEvent))).scalars().all()
    assert sig.occurrence_count == 6 and len(links) == 6


# ── reading ───────────────────────────────────────────────────────────────────


async def test_a_published_pulse_lists_its_signals_with_count_window_and_questions(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock)
    await open_one(db_session, clock, n=6, key=KEY2, prefix="my withdrawal is stuck")
    await publish(db_session)
    got = await pulse_signals(db_session, "p1")
    assert [(d.cluster_key, d.count, d.consumed) for d in got] == [(KEY2, 6, True), (KEY, 5, True)]
    first = got[1]
    assert first.window_start < first.window_end and first.total_questions == 5
    assert [q.text for q in first.questions] == [
        f"why was I charged exit load {i}" for i in range(5)
    ]
    assert all(q.question_id and q.received_at for q in first.questions)


async def test_the_question_list_is_limited_but_the_total_is_not(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock, n=7)
    await publish(db_session)
    [d] = await pulse_signals(db_session, "p1", limit=3)
    assert len(d.questions) == 3 and d.total_questions == 7 and d.count == 7


async def test_a_signal_is_listed_only_under_the_pulse_that_consumed_it(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock)
    await publish(db_session, "p1")
    db_session.add(
        Pulse(pulse_id="p2", status="published", taxonomy_version=2, content="x", word_count=1)
    )
    await db_session.commit()
    assert await pulse_signals(db_session, "p2") == []
    assert len(await pulse_signals(db_session, "p1")) == 1


async def test_a_preview_shows_the_open_signals_and_marks_them_not_consumed(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock)
    await publish(db_session, "pv", status="preview")
    [d] = await pulse_signals(db_session, "pv")
    assert d.consumed is False and d.total_questions == 5


async def test_an_unknown_pulse_is_none(db_session):
    assert await pulse_signals(db_session, "nope") is None


async def test_no_session_id_is_returned(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock)
    await publish(db_session)
    [d] = await pulse_signals(db_session, "p1")
    assert "session" not in str(d.to_dict()) and "s-why" not in str(d.to_dict())


# ── the operator API ─────────────────────────────────────────────────────────


def client(db_session, token=TOKEN):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    app = create_app(session_factory=factory, token=token)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_the_endpoint_returns_signals_and_questions(db_session):
    clock = FrozenClock(T0)
    await open_one(db_session, clock)
    await publish(db_session)
    async with client(db_session) as c:
        r = await c.get("/api/pulses/p1/signals", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    [s] = body["signals"]
    assert (s["cluster_key"], s["count"], s["consumed"], s["total_questions"]) == (KEY, 5, True, 5)
    assert s["questions"][0]["text"] == "why was I charged exit load 0"
    assert s["window_start"] < s["window_end"]


async def test_the_endpoint_needs_the_token_and_knows_missing_pulses(db_session):
    async with client(db_session) as c:
        assert (await c.get("/api/pulses/p1/signals")).status_code == 401
        assert (await c.get("/api/pulses/nope/signals", headers=AUTH)).status_code == 404
        assert (await c.get("/api/pulses/nope/signals?limit=0", headers=AUTH)).status_code == 422
