"""Pulse integration of the support signal (task 4.3): the weekly loop reports open signals and consumes them
with the claim, never in a preview, a blocked run or a rolled-back claim."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.core.db import Pulse, SupportSignal
from src.core.taxonomy import taxonomy
from src.weekly_loop.pulse_generator import MAX_WORDS, count_words
from src.weekly_loop.pulse_generator import SupportSignal as PulseSignal
from src.weekly_loop.support_signals import consume_signals, open_signals
from src.weekly_loop.validators import ValidationReport, Violation
from tests.unit.test_pulse_generator import END, three_themes
from tests.unit.test_weekly_pipeline import (
    SpyValidators,
    add_ingestion,
    alert_codes,
    build,
    fresh_corpus_only,
)


@pytest.fixture
async def week(db_session):
    result, reviews = await three_themes(db_session)
    await add_ingestion(db_session)  # a fresh corpus, so no stale-corpus warning
    await db_session.commit()
    return result, reviews


KEY = "fees_charges:exit_load"
KEY2 = "account_money:withdrawals"


async def add_signal(session, key=KEY, count=6, *, version=2, consumed=False, days_ago=2):
    row = SupportSignal(
        question_cluster_label=key,
        cluster_key=key,
        taxonomy_version=version,
        consumed=consumed,
        occurrence_count=count,
        window_start=END - timedelta(days=days_ago + 7),
        window_end=END - timedelta(days=days_ago),
    )
    session.add(row)
    await session.commit()
    return row


async def rows(session):
    return list((await session.execute(select(SupportSignal))).scalars())


# ── reading ───────────────────────────────────────────────────────────────────


async def test_open_signals_are_read_largest_first_for_the_current_version_only(db_session):
    await add_signal(db_session, KEY, 6)
    await add_signal(db_session, KEY2, 9)
    await add_signal(db_session, "trading_investing:general", 7, version=1)
    await add_signal(db_session, "app_performance:general", 8, consumed=True)
    got = await open_signals(db_session, 2)
    assert [(s.cluster_key, s.count) for s in got] == [(KEY2, 9), (KEY, 6)]
    assert all(s.signal_id for s in got) and all(s.window_start < s.window_end for s in got)


# ── a published pulse reports and consumes ───────────────────────────────────


async def test_a_published_pulse_reports_each_open_signal_and_consumes_it(db_session, week):
    result, _ = week
    a = await add_signal(db_session, KEY, 6)
    b = await add_signal(db_session, KEY2, 9)
    pipe, docs, gmail = build(result)
    r = await pipe.run(db_session)

    assert r.outcome == "published"
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" in pulse.content
    assert f"{KEY2}: 9 questions" in pulse.content and f"{KEY}: 6 questions" in pulse.content
    assert (
        pulse.word_count <= MAX_WORDS == count_words(pulse.content) or pulse.word_count <= MAX_WORDS
    )
    for row in await rows(db_session):
        await db_session.refresh(row)
        assert row.consumed is True and row.target_pulse_id == pulse.pulse_id
    assert {a.signal_id, b.signal_id} == {row.signal_id for row in await rows(db_session)}
    assert next(s for s in r.steps if s.name == "persist").detail["signals_consumed"] == 2
    ((_, dargs),) = docs.calls  # the Doc carries the key, count and window, never question text
    assert KEY in dargs["content"]


async def test_a_signal_that_was_already_consumed_is_not_reported_again(db_session, week):
    result, _ = week
    await add_signal(db_session, KEY, 6, consumed=True)
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" not in pulse.content


async def test_a_signal_of_another_taxonomy_version_is_not_reported(db_session, week):
    result, _ = week
    await add_signal(db_session, KEY, 6, version=1)
    pipe, _, _ = build(result)
    await pipe.run(db_session)
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert "Support signals" not in pulse.content
    assert (await rows(db_session))[0].consumed is False


async def test_a_signal_that_fits_no_pulse_text_stays_open(db_session, week):
    result, _ = week
    keys = [k for k in taxonomy.cluster_keys if taxonomy.themes[k.split(":")[0]].reportable]
    for key in keys:  # far more than the 250-word cap allows
        await add_signal(db_session, key, 6)
    pipe, _, _ = build(result)
    r = await pipe.run(db_session)
    assert r.outcome == "published"
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    done = [s for s in await rows(db_session) if s.consumed]
    left = [s for s in await rows(db_session) if not s.consumed]
    # The cap holds; only the printed signals were consumed; the rest wait for the next pulse.
    assert pulse.word_count <= MAX_WORDS and done and left
    assert len(done) == pulse.content.count(" questions, ")
    assert all(s.cluster_key in pulse.content for s in done)


# ── no consumption without a published claim ─────────────────────────────────


async def test_a_manual_preview_reports_signals_but_consumes_none(db_session, week):
    result, _ = week
    await add_signal(db_session, KEY, 6)
    pipe, _, _ = build(result)
    r = await pipe.run(db_session, trigger="manual")
    assert r.is_preview
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert pulse.status == "preview" and f"{KEY}: 6 questions" in pulse.content
    row = (await rows(db_session))[0]
    assert row.consumed is False and row.target_pulse_id is None


async def test_a_second_preview_and_then_the_real_run_still_report_the_signal(db_session, week):
    result, _ = week
    await add_signal(db_session, KEY, 6)
    pipe, _, _ = build(result)
    await pipe.run(db_session, trigger="manual")
    await pipe.run(db_session, trigger="manual")
    assert (await rows(db_session))[0].consumed is False
    r = await pipe.run(db_session)
    assert r.outcome == "published"
    row = (await rows(db_session))[0]
    await db_session.refresh(row)
    assert row.consumed is True


async def test_a_blocked_run_leaves_the_signal_open(db_session, week):
    result, _ = week
    await add_signal(db_session, KEY, 6)
    report = ValidationReport((Violation("pulse", "quote_not_verbatim"),))
    pipe, _, _ = build(result, validators=SpyValidators(report))
    r = await pipe.run(db_session)
    assert r.outcome == "blocked"
    row = (await rows(db_session))[0]
    assert row.consumed is False and row.target_pulse_id is None
    assert await alert_codes(db_session) == ["validation_blocked"]


async def test_a_rolled_back_claim_leaves_the_signal_open(db_session, week):
    from datetime import date

    from src.core.db import Review

    result, _ = week
    await add_signal(db_session, KEY, 6)
    pipe, _, _ = build(result)
    real = pipe._generator.generate

    async def late_review(*a, **k):  # a review lands after the window was previewed: claim_mismatch
        draft = await real(*a, **k)
        db_session.add(
            Review(
                synthetic_review_id="rev-late",
                hashed_store_id="h-late",
                rating=1,
                text_redacted="late review about charges",
                review_date=date(2026, 11, 29),
                ingested_on=END,
            )
        )
        await db_session.flush()
        return draft

    pipe._generator.generate = late_review
    r = await pipe.run(db_session)
    assert r.reason == "claim_mismatch"
    row = (await rows(db_session))[0]
    await db_session.refresh(row)
    assert row.consumed is False and row.target_pulse_id is None


async def test_a_signal_whose_peak_rose_after_it_was_read_stays_open(db_session):
    row = await add_signal(db_session, KEY, 6)
    read = (await open_signals(db_session, 2))[0]
    row.occurrence_count = 8  # the tracker raised the peak while the run was working
    await db_session.commit()
    p = Pulse(pulse_id="p1", status="validated", taxonomy_version=2, content="x", word_count=1)
    db_session.add(p)
    await db_session.flush()
    assert await consume_signals(db_session, "p1", [read]) == 0
    await db_session.refresh(row)
    assert row.consumed is False


# ── a quiet window still reports them ────────────────────────────────────────


async def test_a_quiet_pulse_still_reports_the_signal_and_consumes_it(db_session):
    await fresh_corpus_only(db_session)
    await add_signal(db_session, KEY, 6)
    pipe, _, _ = build(SimpleNamespace())
    r = await pipe.run(db_session)
    assert r.outcome == "published" and r.info["quiet"] == "no_reviews"
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert f"{KEY}: 6 questions" in pulse.content
    row = (await rows(db_session))[0]
    await db_session.refresh(row)
    assert row.consumed is True


def test_the_pulse_signal_dataclass_keeps_working_without_an_id():
    s = PulseSignal(KEY, 3, END - timedelta(days=1), END)
    assert s.signal_id is None


async def test_the_doc_and_the_email_carry_counts_and_the_window_but_never_question_text(
    db_session, week
):
    from src.core.clock import FrozenClock
    from src.core.db import Question
    from src.response_loop.signal_tracker import record_cluster_event, update_signal
    from tests.unit.test_signal_threshold import CFG, pat

    result, _ = week
    clock = FrozenClock(END - timedelta(days=1))
    secret = "ZZ-REDACTED-QUESTION-TEXT"
    for i in range(5):
        q = Question(text_redacted=f"{secret} {i}", session_id=f"s{i}")
        db_session.add(q)
        await db_session.flush()
        ev = await record_cluster_event(db_session, q, pat(KEY), clock=clock)
        await update_signal(db_session, ev, clock=clock, cfg=CFG)
        clock.advance(timedelta(minutes=1))
    await db_session.commit()

    pipe, docs, gmail = build(result)
    r = await pipe.run(db_session)
    assert r.outcome == "published"
    ((_, dargs),) = docs.calls
    ((_, gargs),) = gmail.calls
    pulse = (await db_session.execute(select(Pulse))).scalar_one()
    assert f"{KEY}: 5 questions" in dargs["content"] and f"{KEY}: 5 questions" in gargs["body"]
    for sent in (dargs["content"], gargs["body"], pulse.content):
        assert secret not in sent
