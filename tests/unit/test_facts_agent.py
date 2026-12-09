"""Facts Agent (task 3.2): a bounded, never-raising wrapper that returns one of four results."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
import structlog

from src.core.answer_generator import Citation, CitedChunk, FactsAnswer
from src.response_loop.facts_agent import (
    HINGLISH,
    FactsAgent,
    FactsResult,
    looks_hinglish,
)

URL = "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth"
CITATION = Citation(URL, date(2026, 12, 1), (CitedChunk("c1", date(2026, 12, 1), "h1"),))
SECRET = "ZZ-SECRET-QUESTION-TEXT"


class StubGenerator:
    def __init__(self, answer=None, *, delay=0.0, error: Exception | None = None):
        self.answer_value = answer
        self.delay, self.error = delay, error
        self.calls: list[str] = []

    async def answer(self, question: str) -> FactsAnswer:
        self.calls.append(question)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.answer_value


def agent(gen, timeout=1.0) -> FactsAgent:
    return FactsAgent(gen, timeout_seconds=timeout)


ANSWERED = FactsAnswer(
    "answered",
    answer="The exit load of HDFC Mid Cap is 1% within 1 year.",
    citation=CITATION,
    source="llm",
    tokens_used=390,
    search_terms=("exit load",),
)


class TestAnswered:
    async def test_carries_the_answer_one_citation_and_a_snapshot(self):
        r = await agent(StubGenerator(ANSWERED)).run("exit load of HDFC Mid Cap?")
        assert r.status == "answered" and r.usable
        assert r.citation_url == URL and r.last_checked == "2026-12-01"
        assert r.snapshot == CITATION.snapshot()
        assert r.snapshot["chunks"][0]["content_hash"] == "h1"
        assert r.render().count("http") == 1 and "last checked 2026-12-01" in r.render()
        assert (r.source, r.tokens_used) == ("llm", 390)

    async def test_an_answer_without_a_citation_is_not_an_answer(self):
        bad = FactsAnswer("answered", answer="1%", citation=None)
        r = await agent(StubGenerator(bad)).run("exit load of HDFC Mid Cap?")
        assert (r.status, r.reason) == ("not_covered", "no_citation") and not r.usable

    async def test_extractive_fallback_keeps_the_citation_and_says_why(self):
        ext = FactsAnswer(
            "answered",
            answer="x",
            citation=CITATION,
            source="extractive",
            fallback_reason="llm_budget:tpm",
        )
        r = await agent(StubGenerator(ext)).run("exit load of HDFC Mid Cap?")
        assert r.usable and r.source == "extractive" and r.fallback_reason == "llm_budget:tpm"


class TestNotCoveredAndAmbiguous:
    async def test_not_covered_carries_the_reason_and_search_terms(self):
        nc = FactsAnswer(
            "not_covered",
            reason="below_threshold",
            search_terms=("nav",),
            unsupported_terms=("nav",),
        )
        r = await agent(StubGenerator(nc)).run("what is the NAV?")
        assert (r.status, r.reason, r.search_terms, r.unsupported_terms) == (
            "not_covered", "below_threshold", ("nav",), ("nav",)
        )  # fmt: skip
        assert not r.usable and r.answer is None and r.citation_url is None
        with pytest.raises(ValueError):
            r.render()

    async def test_ambiguous_scheme_lists_the_candidates(self):
        amb = FactsAnswer(
            "ambiguous_scheme", candidate_scheme_ids=("hdfc-mid-cap", "hdfc-small-cap")
        )
        r = await agent(StubGenerator(amb)).run("what is the exit load?")
        assert r.status == "ambiguous_scheme" and r.candidate_scheme_ids == (
            "hdfc-mid-cap",
            "hdfc-small-cap",
        )
        assert not r.usable


class TestUnavailable:
    async def test_a_hung_call_times_out_instead_of_hanging(self):
        gen = StubGenerator(ANSWERED, delay=5)
        r = await agent(gen, timeout=0.05).run("exit load of HDFC Mid Cap?")
        assert (r.status, r.reason) == ("unavailable", "timeout")
        assert r.elapsed_ms < 1000

    @pytest.mark.parametrize("exc", [RuntimeError("boom"), ValueError("x"), KeyError("k")])
    async def test_any_failure_is_unavailable_and_never_raised(self, exc):
        r = await agent(StubGenerator(error=exc)).run("exit load of HDFC Mid Cap?")
        assert r.status == "unavailable" and r.reason == f"error:{type(exc).__name__}"

    async def test_cancellation_is_not_swallowed(self):
        gen = StubGenerator(ANSWERED, delay=5)
        task = asyncio.create_task(agent(gen, timeout=10).run("exit load of HDFC Mid Cap?"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class TestHinglish:
    @pytest.mark.parametrize(
        "question",
        [
            "HDFC ELSS mein lock-in kitne saal ka hai?",
            "HDFC Small Cap ka fund manager kaun hai?",
            "Groww pe stocks mein brokerage kitna lagta hai?",
            "capital gains statement kaise download karu?",
        ],
    )
    async def test_is_not_covered_without_any_retrieval_or_model_call(self, question):
        gen = StubGenerator(ANSWERED)
        r = await agent(gen).run(question)
        assert (r.status, r.reason) == ("not_covered", HINGLISH)
        assert gen.calls == []

    @pytest.mark.parametrize(
        "question",
        [
            "What is the exit load of HDFC Mid Cap Fund?",
            "Who is the fund manager of HDFC Small Cap?",
            "What is the minimum SIP amount for HDFC ELSS?",
            "Can I download my statement?",  # no marker at all
            "Which fund do I ka?",  # one marker only
        ],
    )
    async def test_english_questions_are_not_mistaken_for_hinglish(self, question):
        assert not looks_hinglish(question)

    async def test_the_detector_needs_two_markers(self):
        assert looks_hinglish("kya hai exit load") and not looks_hinglish("kya exit load")


class TestInputs:
    @pytest.mark.parametrize("question", ["", "   ", "\n\t"])
    async def test_empty_input_is_not_covered_and_costs_nothing(self, question):
        gen = StubGenerator(ANSWERED)
        r = await agent(gen).run(question)
        assert (r.status, r.reason) == ("not_covered", "empty_question") and gen.calls == []

    async def test_the_question_passed_on_is_exactly_the_one_given(self):
        gen = StubGenerator(ANSWERED)
        await agent(gen).run("exit load of HDFC Mid Cap?")
        assert gen.calls == ["exit load of HDFC Mid Cap?"]


class TestLogging:
    async def test_one_line_per_call_without_the_question(self):
        with structlog.testing.capture_logs() as logs:
            await agent(StubGenerator(ANSWERED)).run(f"exit load of HDFC Mid Cap? {SECRET}")
            await agent(StubGenerator(error=RuntimeError(SECRET))).run(f"exit load {SECRET}")
            await agent(StubGenerator(ANSWERED)).run("HDFC ka fund manager kaun hai?")
        lines = [e for e in logs if e["event"] == "facts_agent"]
        assert [e["status"] for e in lines] == ["answered", "unavailable", "not_covered"]
        assert all(e["agent"] == "facts" and "elapsed_ms" in e for e in lines)
        assert SECRET not in repr(logs)


def test_the_result_is_immutable():
    r = FactsResult("not_covered")
    with pytest.raises(AttributeError):
        r.status = "answered"  # type: ignore[misc]


class TestNamedSchemes:
    """Task 3.7: the Composer links one scheme's page from the schemes the question named (arch §8.4 rule 3)."""

    async def test_the_schemes_the_question_named_are_carried_for_every_status(self):
        from types import SimpleNamespace

        retrieval = SimpleNamespace(scheme_ids=("hdfc-small-cap",))
        for answer in (
            FactsAnswer("not_covered", reason="below_threshold", retrieval=retrieval),
            FactsAnswer(
                "answered", answer="x", citation=CITATION, source="llm", retrieval=retrieval
            ),
        ):
            r = await agent(StubGenerator(answer)).run(
                "What returns can I expect from HDFC Small Cap?"
            )
            assert r.scheme_ids == ("hdfc-small-cap",), r.status

    async def test_no_retrieval_means_no_schemes(self):
        r = await agent(StubGenerator(ANSWERED)).run("What is the exit load of HDFC Mid Cap?")
        assert r.scheme_ids == ()
