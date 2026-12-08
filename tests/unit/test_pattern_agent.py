"""Pattern Agent (task 3.3): an LLM label, then counts and the arch §8.5 rules in code."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.core.clock import FrozenClock
from src.core.db import Base, Review, ReviewLabel
from src.core.llm import LLMResponse
from src.core.rate_limit import LLMBudgetExceeded
from src.core.taxonomy import taxonomy
from src.response_loop.pattern_agent import (
    PatternAgent,
    Thresholds,
    classify,
    load_thresholds,
)
from src.weekly_loop.clusterer import ReviewClusterer, _Batch

T = load_thresholds()
HORIZON = date(2026, 12, 6)  # the latest classified review
TODAY = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)  # 2 days after the horizon
KEY = "trading_investing:general"
SECRET = "ZZ-SECRET-QUESTION-TEXT"
QUESTION = "Why is my order stuck and the chart not loading?"


class ScriptedLLM:
    provider_name = "openai"

    def __init__(
        self, reply="r1|trading_investing:general", *, finish="stop", error=None, delay=0.0
    ):
        self.reply, self.finish, self.error, self.delay = reply, finish, error, delay
        self.prompts: list[str] = []

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return LLMResponse(self.reply, "m", 120, 8, finish_reason=self.finish)


@pytest_asyncio.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'p.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


_n = 0


async def seed(factory, key, day, n, *, version=None):
    """n reviews on *day*, each labelled *key* under the taxonomy version."""
    global _n
    theme, sub = key.split(":")
    async with factory() as session:
        for _ in range(n):
            _n += 1
            session.add(
                Review(
                    synthetic_review_id=f"r{_n}", hashed_store_id=f"h{_n}", rating=3,
                    text_redacted="x", review_date=day,
                )
            )  # fmt: skip
            await session.flush()
            session.add(
                ReviewLabel(
                    synthetic_review_id=f"r{_n}", taxonomy_version=version or taxonomy.version,
                    theme_id=theme, subtopic=sub, source="model", labelled_at=TODAY,
                )
            )  # fmt: skip
        await session.commit()


def weeks_of(horizon=HORIZON):
    """(start, end) of c0..c3."""
    return [
        (horizon - timedelta(days=7 * (k + 1) - 1), horizon - timedelta(days=7 * k))
        for k in range(4)
    ]


async def history(factory, per_week: list[int], other_per_week: int = 20, horizon=HORIZON):
    """KEY has per_week[k] reviews in week k (c0 first); every week also has filler reviews of another key."""
    for k, n in enumerate(per_week):
        start, end = weeks_of(horizon)[k]
        await seed(factory, KEY, end, n)
        await seed(factory, "app_performance:general", start, other_per_week)


def agent(factory, llm=None, *, clock=None, **kw) -> PatternAgent:
    return PatternAgent(factory, llm or ScriptedLLM(), clock=clock or FrozenClock(TODAY), **kw)


# ── The rules, as a pure table ────────────────────────────────────────────────


class TestClassifyRules:
    @pytest.mark.parametrize(
        ("c0", "prior", "expected"),
        [
            (2, [1, 1, 1], "one-off"),
            (0, [4, 4, 4], "one-off"),
            (3, [3, 3, 3], "recurring"),
            (4, [], "recurring"),
            (5, [3, 3, 3], "rising"),  # 5 >= 1.5 x 3 = 4.5
            (5, [4, 4, 4], "recurring"),  # 5 < 6
            (6, [4, 4, 4], "rising"),  # exactly 1.5 x
            (9, [3, 3], "rising"),  # two prior weeks are enough
            (20, [3], "recurring"),  # one prior week is never enough for rising
            (20, [], "recurring"),
            (4, [0, 0, 0], "recurring"),  # below the rising floor of 5
            (5, [0, 0, 0], "rising"),
        ],
    )
    def test_table(self, c0, prior, expected):
        assert classify(c0, prior, T) == expected

    def test_the_baseline_is_the_mean_of_the_weeks_given_not_a_fixed_three(self):
        # [10, 0] has a mean of 5: c0 of 8 is above 1.5 x 5 = 7.5. A fixed /3 would give 3.3 and the same answer
        # here; [10] + a missing week counted as zero would not. The caller passes only weeks that exist.
        assert classify(8, [10, 0], T) == "rising"
        assert classify(7, [10, 0], T) == "recurring"

    def test_thresholds_come_from_config(self):
        assert (T.recurring_min_count, T.rising_min_count, T.rising_ratio) == (3, 5, 1.5)
        assert (T.rising_min_prior_weeks, T.max_stale_days, T.history_weeks) == (2, 14, 4)
        strict = Thresholds(recurring_min_count=10)
        assert classify(5, [], strict) == "one-off"


# ── Counting from the labels ──────────────────────────────────────────────────


class TestCounts:
    async def test_the_real_data_regressions_flat_keys_are_not_rising(self, factory):
        """Measured 2026-12-06: 20 vs 18 and 22, and 19 vs 16 and 12, were called rising when a missing week was zero."""
        await history(factory, [20, 18, 22])
        r = await agent(factory).run(QUESTION)
        assert r.classification == "recurring"
        assert (r.count, r.comparison, r.prior_weeks) == (20, (18, 22, None), 2)
        assert r.baseline == 20.0
        await history_second(factory)

    async def test_three_weeks_of_history_can_still_rise(self, factory):
        await history(factory, [12, 3, 4])
        r = await agent(factory).run(QUESTION)
        assert r.classification == "rising" and r.count == 12 and r.comparison == (3, 4, None)

    async def test_two_weeks_of_history_is_at_most_recurring(self, factory):
        await history(factory, [30, 1])
        r = await agent(factory).run(QUESTION)
        assert r.classification == "recurring" and r.prior_weeks == 1  # c0 alone cannot be a trend

    async def test_one_week_of_history_is_insufficient(self, factory):
        await history(factory, [30])
        r = await agent(factory).run(QUESTION)
        assert (r.classification, r.reason) == ("insufficient_data", "short_history")
        assert r.count == 30  # still reported, not hidden

    async def test_a_partial_week_at_the_start_of_history_is_not_a_week(self, factory):
        starts = weeks_of()
        await seed(factory, KEY, starts[0][1], 5)
        await seed(factory, "app_performance:general", starts[0][0], 5)
        # history begins mid-way through c1: a 3-day sliver is not a full week
        await seed(factory, KEY, starts[1][1], 9)
        await seed(factory, "app_performance:general", starts[1][1] - timedelta(days=2), 1)
        r = await agent(factory).run(QUESTION)
        assert (r.classification, r.reason) == ("insufficient_data", "short_history")

    async def test_a_week_with_no_reviews_at_all_is_missing_not_zero(self, factory):
        w = weeks_of()
        for k in (0, 1, 3):  # c2 has no data of any kind: the fetch was missed
            await seed(factory, KEY, w[k][1], 8 if k == 0 else 4)
            await seed(factory, "app_performance:general", w[k][0], 10)
        r = await agent(factory).run(QUESTION)
        assert r.comparison == (4, None, 4) and r.prior_weeks == 2
        assert (
            r.baseline == 4.0 and r.classification == "rising"
        )  # 8 >= 1.5 x 4; with c2 as 0 it would be 2.7

    async def test_a_week_with_other_reviews_but_none_for_this_key_is_a_real_zero(self, factory):
        await history(factory, [6, 0, 0])
        r = await agent(factory).run(QUESTION)
        assert r.comparison == (0, 0, None) and r.classification == "rising"

    async def test_counts_come_only_from_the_current_taxonomy_version(self, factory):
        await history(factory, [3, 3, 3])
        old = taxonomy.version + 5
        await seed(factory, KEY, HORIZON, 50, version=old)  # another vocabulary's labels
        r = await agent(factory).run(QUESTION)
        assert r.count == 3 and r.classification == "recurring"

    async def test_a_taxonomy_version_change_is_insufficient_until_relabelled(self, factory):
        for _start, end in weeks_of()[:3]:
            await seed(factory, KEY, end, 10, version=taxonomy.version - 1)
        r = await agent(factory).run(QUESTION)
        assert (r.classification, r.reason) == ("insufficient_data", "no_labelled_reviews")
        assert r.count is None

    async def test_no_data_at_all_is_insufficient_not_a_crash(self, factory):
        r = await agent(factory).run(QUESTION)
        assert (r.classification, r.reason, r.cluster_key) == (
            "insufficient_data", "no_labelled_reviews", KEY
        )  # fmt: skip

    async def test_the_window_is_the_seven_days_ending_at_the_horizon(self, factory):
        await history(factory, [4, 4, 4])
        r = await agent(factory).run(QUESTION)
        assert (r.window_start, r.window_end, r.data_through) == (
            date(2026, 11, 30),
            HORIZON,
            HORIZON,
        )


async def history_second(factory):
    """A second flat pair, 19 vs 16 and 12, on its own key: 19 < 1.5 x 14."""
    for k, n in enumerate([19, 16, 12]):
        await seed(factory, "support_trust:fraud_privacy", weeks_of()[k][1], n)
    r = await PatternAgent(
        factory, ScriptedLLM("r1|support_trust:fraud_privacy"), clock=FrozenClock(TODAY)
    ).run("someone took money from my account")
    assert r.classification == "recurring" and r.count == 19


# ── Staleness: the data horizon, not "now" ────────────────────────────────────


class TestFreshness:
    async def test_buckets_end_at_the_horizon_not_now(self, factory):
        """Judged 7 days after the last fetch, real data turned all 12 keys into one-off. It must not."""
        await history(factory, [6, 6, 6])
        fresh = await agent(factory, clock=FrozenClock(datetime(2026, 12, 7, tzinfo=UTC))).run(
            QUESTION
        )
        week_later = await agent(
            factory, clock=FrozenClock(datetime(2026, 12, 13, tzinfo=UTC))
        ).run(QUESTION)
        assert fresh.classification == week_later.classification == "recurring"
        assert (fresh.count, week_later.count) == (6, 6)
        assert (fresh.stale_days, week_later.stale_days) == (1, 7)

    async def test_beyond_14_days_is_insufficient_never_one_off(self, factory):
        await history(factory, [6, 6, 6])
        r = await agent(factory, clock=FrozenClock(HORIZON_PLUS(15))).run(QUESTION)
        assert (r.classification, r.reason, r.stale_days) == ("insufficient_data", "stale_data", 15)
        assert r.data_through == HORIZON

    async def test_exactly_14_days_is_still_usable(self, factory):
        await history(factory, [6, 6, 6])
        r = await agent(factory, clock=FrozenClock(HORIZON_PLUS(14))).run(QUESTION)
        assert r.classification == "recurring" and r.stale_days == 14

    async def test_the_result_says_how_fresh_the_counts_are(self, factory):
        await history(factory, [6, 6, 6])
        r = await agent(factory).run(QUESTION)
        assert (
            "06 Dec 2026" in r.freshness
            and "2 days ago" in r.freshness
            and "weekly run" in r.freshness
        )

    async def test_today_is_the_indian_date(self, factory):
        await history(factory, [6, 6, 6])
        late = datetime(2026, 12, 7, 20, 0, tzinfo=UTC)  # 01:30 IST on the 8th
        r = await agent(factory, clock=FrozenClock(late)).run(QUESTION)
        assert r.stale_days == 2


def HORIZON_PLUS(days: int) -> datetime:
    return datetime.combine(
        HORIZON + timedelta(days=days), datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=8)


# ── The label step ────────────────────────────────────────────────────────────


class TestLabelStep:
    @pytest.mark.parametrize("key", ["other:general", "generic_feedback:general"])
    async def test_catch_alls_are_not_applicable_and_never_touch_the_database(self, key):
        def boom():
            raise AssertionError("the database must not be read for a catch-all")

        r = await PatternAgent(boom, ScriptedLLM(f"r1|{key}"), clock=FrozenClock(TODAY)).run(
            QUESTION
        )
        assert (r.classification, r.reason, r.cluster_key) == ("not_applicable", "catch_all", key)
        assert r.count is None

    async def test_a_short_question_naming_nothing_is_generic_without_a_model_call(self):
        llm = ScriptedLLM()
        r = await PatternAgent(lambda: None, llm, clock=FrozenClock(TODAY)).run("hello app")
        assert (r.classification, r.label_source, r.tokens_used) == (
            "not_applicable",
            "prefilter",
            0,
        )
        assert llm.prompts == []

    async def test_a_short_question_naming_a_theme_keyword_does_go_to_the_model(self, factory):
        llm = ScriptedLLM("r1|fees_charges:brokerage")
        r = await agent(factory, llm).run("brokerage?")
        assert len(llm.prompts) == 1 and r.cluster_key == "fees_charges:brokerage"

    async def test_an_unknown_label_becomes_other_and_is_marked_invalid(self):
        r = await PatternAgent(
            lambda: None, ScriptedLLM("r1|made_up:thing"), clock=FrozenClock(TODAY)
        ).run(QUESTION)
        assert (r.classification, r.cluster_key, r.label_valid) == (
            "not_applicable",
            "other:general",
            False,
        )

    async def test_the_prompt_is_the_clusterers_own_so_a_question_and_a_review_get_one_label(
        self, factory
    ):
        llm = ScriptedLLM()
        await agent(factory, llm).run(QUESTION)
        clusterer = ReviewClusterer(llm, taxonomy)
        review = SimpleNamespace(text_redacted=QUESTION)
        assert llm.prompts[0] == clusterer._prompt(_Batch([review]))
        assert clusterer.system_prompt == clusterer._system

    async def test_the_model_label_is_validated_with_the_taxonomy(self, factory):
        llm = ScriptedLLM("r1|fees_charges:exit_load")
        r = await agent(factory, llm).run("What is the exit load?")
        assert r.cluster_key == "fees_charges:exit_load" and taxonomy.is_valid_cluster_key(
            r.cluster_key
        )


class TestUnavailable:
    async def test_an_exhausted_budget_is_unavailable(self):
        llm = ScriptedLLM(error=LLMBudgetExceeded("tpd", "daily cap", None))
        r = await PatternAgent(lambda: None, llm, clock=FrozenClock(TODAY)).run(QUESTION)
        assert (r.classification, r.reason) == ("unavailable", "llm_budget:tpd")

    async def test_a_reply_cut_off_by_the_token_cap_is_never_parsed(self):
        llm = ScriptedLLM(
            "r1|trading_investing:general", finish="length"
        )  # looks valid, but is cut off
        r = await PatternAgent(lambda: None, llm, clock=FrozenClock(TODAY)).run(QUESTION)
        assert (r.classification, r.reason, r.cluster_key) == ("unavailable", "truncated", None)
        assert r.tokens_used == 128

    @pytest.mark.parametrize(
        "reply", ["", "I think this is about trading", "r2|trading_investing:general"]
    )
    async def test_a_reply_with_no_label_line_is_unavailable(self, reply):
        r = await PatternAgent(lambda: None, ScriptedLLM(reply), clock=FrozenClock(TODAY)).run(
            QUESTION
        )
        assert (r.classification, r.reason) == ("unavailable", "unparseable")

    async def test_the_mock_provider_cannot_label(self):
        llm = ScriptedLLM()
        llm.provider_name = "mock"
        r = await PatternAgent(lambda: None, llm, clock=FrozenClock(TODAY)).run(QUESTION)
        assert (r.classification, r.reason) == ("unavailable", "no_llm_provider")

    async def test_a_hung_model_times_out_instead_of_hanging(self):
        r = await PatternAgent(
            lambda: None, ScriptedLLM(delay=5), clock=FrozenClock(TODAY), timeout_seconds=0.05
        ).run(QUESTION)
        assert (r.classification, r.reason) == ("unavailable", "timeout") and r.elapsed_ms < 1000

    @pytest.mark.parametrize("exc", [RuntimeError("boom"), ValueError("v")])
    async def test_a_model_error_is_unavailable_and_never_raised(self, exc):
        r = await PatternAgent(lambda: None, ScriptedLLM(error=exc), clock=FrozenClock(TODAY)).run(
            QUESTION
        )
        assert r.classification == "unavailable" and r.reason == f"error:{type(exc).__name__}"

    async def test_a_database_failure_is_unavailable_not_a_crash(self):
        def broken():
            raise OSError("db down")

        r = await PatternAgent(broken, ScriptedLLM(), clock=FrozenClock(TODAY)).run(QUESTION)
        assert (r.classification, r.reason) == ("unavailable", "error:OSError")

    async def test_cancellation_is_not_swallowed(self):
        task = asyncio.create_task(
            PatternAgent(
                lambda: None, ScriptedLLM(delay=5), clock=FrozenClock(TODAY), timeout_seconds=10
            ).run(QUESTION)
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    @pytest.mark.parametrize("question", ["", "   ", "\n"])
    async def test_empty_input_costs_nothing(self, question):
        llm = ScriptedLLM()
        r = await PatternAgent(lambda: None, llm, clock=FrozenClock(TODAY)).run(question)
        assert r.classification == "not_applicable" and llm.prompts == []


# ── Output and logging ────────────────────────────────────────────────────────


class TestOutput:
    async def test_counted_is_true_only_for_the_three_count_based_results(self, factory):
        await history(factory, [6, 6, 6])
        assert (await agent(factory).run(QUESTION)).counted
        assert not (
            await PatternAgent(
                lambda: None, ScriptedLLM("r1|other:general"), clock=FrozenClock(TODAY)
            ).run(QUESTION)
        ).counted

    async def test_the_summary_is_plain_data_and_contains_no_question(self, factory):
        await history(factory, [6, 6, 6])
        r = await agent(factory).run(f"{QUESTION} {SECRET}")
        s = r.summary()
        assert s["classification"] == "recurring" and s["window"] == ["2026-11-30", "2026-12-06"]
        assert SECRET not in repr(s)

    async def test_one_log_line_per_call_with_no_question_text(self, factory):
        await history(factory, [6, 6, 6])
        with structlog.testing.capture_logs() as logs:
            await agent(factory).run(f"{QUESTION} {SECRET}")
            await PatternAgent(
                lambda: None, ScriptedLLM(error=RuntimeError(SECRET)), clock=FrozenClock(TODAY)
            ).run(f"{QUESTION} {SECRET}")
        lines = [e for e in logs if e["event"] == "pattern_agent"]
        assert [e["classification"] for e in lines] == ["recurring", "unavailable"]
        assert all(e["agent"] == "pattern" for e in lines)
        assert SECRET not in repr(logs)

    async def test_the_agent_only_reads_the_database(self, factory):
        await history(factory, [6, 6, 6])
        from sqlalchemy import func, select

        async def total():
            async with factory() as s:
                return await s.scalar(select(func.count()).select_from(ReviewLabel))

        before = await total()
        await agent(factory).run(QUESTION)
        assert await total() == before
