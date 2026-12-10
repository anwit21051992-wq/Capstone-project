"""Controller canonical check (task 4.6): deterministic, exactly-one match, active explainers only."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core import canonical_store as store
from src.core.db import FeeExplainer
from src.response_loop.canonical_lookup import CanonicalStoreLookup, match_topics
from src.response_loop.controller import CanonicalMatch
from tests.unit.test_controller import (
    ANSWERED,
    CLEAN,
    NOT_COVERED,
    URL,
    controller,
    flagged,
    question,
)

NOW = datetime(2026, 12, 10, 12, 0)
CONTENT = "- HDFC Large Cap has an exit load of 1% if redeemed within 1 year."


async def publish(session, topic="exit_load", **kw) -> FeeExplainer:
    row = FeeExplainer(
        fee_topic=topic,
        content=kw.pop("content", CONTENT),
        bullet_count=1,
        source_link_1="https://www.hdfcfund.com/a",
        source_link_2="https://www.hdfcfund.com/b",
        last_checked=date(2026, 11, 20),
        **kw,
    )
    await store.publish_canonical(session, row, now=NOW)
    await session.commit()
    return row


def lookup(db_session) -> CanonicalStoreLookup:
    return CanonicalStoreLookup(async_sessionmaker(db_session.bind, expire_on_commit=False))


# ── the match ────────────────────────────────────────────────────────────────


async def test_a_question_with_one_active_topic_keyword_matches_with_a_snapshot(db_session):
    row = await publish(db_session)
    m = await lookup(db_session).find("Why was I charged an exit load on my redemption?")
    assert m == CanonicalMatch(
        row.explainer_id,
        "exit_load",
        CONTENT,
        ("https://www.hdfcfund.com/a", "https://www.hdfcfund.com/b"),
        date(2026, 11, 20),
    )


@pytest.mark.parametrize(
    "text",
    [
        "WHAT IS THE EXIT LOAD?",  # case-insensitive
        "is there an exit-load if I leave early",
        "Why did they cut a redemption charge when I sold?",  # phrased differently from the explainer
    ],
)
async def test_keywords_match_whatever_the_wording_or_case(db_session, text):
    await publish(db_session)
    assert (await lookup(db_session).find(text)).fee_topic == "exit_load"


async def test_no_keyword_no_match(db_session):
    await publish(db_session)
    assert await lookup(db_session).find("How do I update my bank account?") is None


async def test_matching_is_by_whole_word(db_session):
    await publish(db_session, "expense_ratio")  # its keywords include the short word "ter"
    lk = lookup(db_session)
    assert await lk.find("This is a terrible app") is None
    assert (await lk.find("What is the TER of this fund?")).fee_topic == "expense_ratio"


# ── zero or several ──────────────────────────────────────────────────────────


async def test_two_active_topics_in_one_question_match_nothing(db_session):
    await publish(db_session, "exit_load")
    await publish(db_session, "brokerage")
    lk = lookup(db_session)
    assert await lk.find("What is the exit load and the brokerage?") is None
    assert (await lk.find("What is the brokerage?")).fee_topic == "brokerage"


async def test_a_topic_without_an_explainer_does_not_block_the_one_that_has_one(db_session):
    await publish(db_session, "exit_load")  # no explainer for brokerage
    m = await lookup(db_session).find("What is the exit load and the brokerage?")
    assert m is not None and m.fee_topic == "exit_load"


async def test_no_active_explainer_means_no_match(db_session):
    assert await lookup(db_session).find("What is the exit load?") is None


async def test_a_retired_explainer_never_matches(db_session):
    row = await publish(db_session)
    await store.retire(db_session, row.explainer_id, now=NOW)
    await db_session.commit()
    assert await lookup(db_session).find("What is the exit load?") is None


async def test_a_preview_explainer_never_matches(db_session):
    db_session.add(
        FeeExplainer(
            fee_topic="exit_load",
            content=CONTENT,
            bullet_count=1,
            source_link_1="https://www.hdfcfund.com/a",
            last_checked=date(2026, 11, 20),
            is_canonical=False,
        )
    )
    await db_session.commit()
    assert await lookup(db_session).find("What is the exit load?") is None


async def test_a_topic_with_no_keywords_never_matches(db_session):
    await publish(db_session, "other_charges")
    assert await lookup(db_session).find("What are the other charges and fees?") is None


async def test_the_match_keeps_its_snapshot_after_a_retire(db_session):
    row = await publish(db_session)
    m = await lookup(db_session).find("What is the exit load?")
    await store.retire(db_session, row.explainer_id, now=NOW)
    await db_session.commit()
    assert (
        m.content == CONTENT and m.explainer_id == row.explainer_id
    )  # the Composer reuses what matched
    assert await lookup(db_session).find("What is the exit load?") is None


def test_match_topics_only_returns_active_ones():
    assert match_topics("exit load and brokerage", {"brokerage"}) == ["brokerage"]
    assert match_topics("exit load and brokerage", set()) == []


# ── through the Controller (precedence, arch §8.4) ───────────────────────────


async def test_a_matching_question_becomes_a_canonical_answer_before_dispatch(db_session):
    row = await publish(db_session)
    row.source_link_1 = URL  # the page Facts answered from is one the explainer cites
    await db_session.commit()
    ctl, stubs = controller(canonical=lookup(db_session))
    a = await ctl.dispatch(question("What is the exit load if I redeem early?"))
    assert (a.draft_type, a.decision.rule, a.canonical.explainer_id) == (
        "canonical_answer",
        "7",
        row.explainer_id,
    )
    # Every agent still ran, and each got only the redacted question.
    for stub in stubs.values():
        assert stub.calls == [(("What is the exit load if I redeem early?",), {})]


async def test_an_advice_question_that_matches_a_canonical_is_still_refused(db_session):
    await publish(db_session)
    ctl, _ = controller(comp=flagged("advice"), canonical=lookup(db_session))
    a = await ctl.dispatch(question("Should I switch funds given the exit load?"))
    assert a.canonical is not None  # it matched ...
    assert (a.draft_type, a.decision.rule) == ("refusal", "2")  # ... and still cannot be used


async def test_a_returns_question_that_matches_a_canonical_is_still_redirected(db_session):
    await publish(db_session)
    ctl, _ = controller(comp=flagged("returns"), canonical=lookup(db_session))
    a = await ctl.dispatch(question("Will the exit load reduce my returns this year?"))
    assert (a.draft_type, a.decision.rule) == ("performance_redirect", "3")


async def test_without_a_usable_fact_a_match_cannot_make_a_canonical_answer(db_session):
    await publish(db_session)
    ctl, _ = controller(facts=NOT_COVERED, comp=CLEAN, canonical=lookup(db_session))
    a = await ctl.dispatch(question("What is the exit load?"))
    assert (a.draft_type, a.decision.rule) == ("not_covered", "6")


async def test_a_hinglish_question_with_a_fee_keyword_follows_the_hinglish_rule(db_session):
    from src.response_loop.facts_agent import FactsResult

    await publish(db_session)
    hinglish = FactsResult("not_covered", reason="hinglish")
    ctl, _ = controller(facts=hinglish, canonical=lookup(db_session))
    a = await ctl.dispatch(question("exit load kitna lagta hai mera paisa nikalne par"))
    assert (a.draft_type, a.decision.rule) == ("needs_human", "6h")  # Hinglish: a person answers


async def test_a_broken_store_means_the_normal_flow_not_a_failed_question(db_session):
    class Broken:
        def __call__(self):
            raise RuntimeError("database is down")

    ctl, _ = controller(facts=ANSWERED, canonical=CanonicalStoreLookup(Broken()))
    a = await ctl.dispatch(question("What is the exit load?"))
    assert a.canonical is None and a.draft_type == "answer"
