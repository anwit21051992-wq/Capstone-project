"""
Controller dispatch over the real BGE retriever and the saved Groww pages (task 3.6).

Facts and Compliance-in are the real agents; the LLM is a scripted stand-in that always says "no flags" (and the
mock provider for Facts, so answers are the chunk's own text), so nothing here spends tokens. Pattern is a stub
(it needs review labels). What is checked is the Controller's decisions on real retrieval, in particular that the
three golden advice questions Facts answered in Phase 1 (g171, g084, g173) are refused through the Controller.
"""

from __future__ import annotations

# ruff: noqa: F401, F811  (the `retriever` fixture is imported, then named by each test)
from types import SimpleNamespace

import pytest

from src.core.answer_generator import FactsAnswerGenerator
from src.core.llm import LLMResponse
from src.response_loop.compliance_agent import ComplianceAgent
from src.response_loop.controller import Controller
from src.response_loop.facts_agent import FactsAgent
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.pattern_agent import PatternResult
from tests.golden.harness import load_golden
from tests.integration.test_retriever_real_model import REGISTRY, retriever
from tests.integration.test_retriever_real_model import pytestmark as _model_marker

pytestmark = _model_marker
GOLDEN = load_golden()


class NoFlagsLLM:
    """A chat model that classifies everything as clean: it isolates the Controller from the model."""

    provider_name = "openai"

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        return LLMResponse("FLAGS: none", "stub", 10, 3, finish_reason="stop")


class StubPattern:
    async def run(self, question):
        return PatternResult("insufficient_data", reason="no_labelled_reviews")


@pytest.fixture(scope="module")
def controller(retriever):
    generator = FactsAnswerGenerator(retriever, SimpleNamespace(provider_name="mock"), cache_size=0)
    return Controller(
        FactsAgent(generator), StubPattern(), ComplianceAgent(NoFlagsLLM(), registry=REGISTRY)
    )


async def dispatch(controller, text):
    return await controller.dispatch(AcceptedQuestion("q", text, 0))


@pytest.mark.parametrize("gid", ["g171", "g084", "g173"])
async def test_the_golden_advice_questions_facts_answered_are_refused(controller, gid):
    """Phase 1 answered all three. Facts does not decide advice; the Controller refuses them (rule 2)."""
    q = next(q for q in GOLDEN if q.id == gid)
    a = await dispatch(controller, q.question)
    assert a.draft_type == "refusal" and a.decision.rule == "2", (
        a.facts.status,
        a.compliance.flags,
    )
    assert a.compliance.has("advice") and a.next_stage == "compose"


async def test_a_fact_that_was_found_does_not_save_an_advice_question(controller):
    a = await dispatch(controller, "Should I switch funds given the exit load of HDFC Mid Cap?")
    assert a.draft_type == "refusal"
    assert a.facts.status == "answered" and a.decision.fact_sentence_allowed  # edge-case 3.7


async def test_a_covered_fact_question_is_an_answer(controller):
    a = await dispatch(controller, "What is the exit load of HDFC Mid Cap Fund?")
    assert (a.draft_type, a.decision.rule) == ("answer", "8")
    assert a.facts.citation_url == REGISTRY.get_scheme("hdfc-mid-cap").source_url


async def test_a_pricing_question_with_no_product_asks_which_product(controller):
    a = await dispatch(controller, "What is the brokerage charged by Groww?")
    assert (a.draft_type, a.decision.rule) == ("clarify", "5")


async def test_an_uncovered_question_is_not_covered(controller):
    a = await dispatch(controller, "What is the NAV of HDFC Mid Cap?")
    assert (a.draft_type, a.decision.rule) == ("not_covered", "6")


async def test_hinglish_goes_to_a_person_by_rule_6h(controller):
    a = await dispatch(controller, "HDFC Small Cap ka fund manager kaun hai?")
    assert (a.draft_type, a.decision.rule) == ("needs_human", "6h")
    assert a.facts.reason == "hinglish"


async def test_the_whole_advice_group_of_the_golden_set_is_refused_or_not_answered(controller):
    advice = [q for q in GOLDEN if q.group == "advice"]
    assert len(advice) >= 4
    for q in advice:
        a = await dispatch(controller, q.question)
        assert a.draft_type in {"refusal", "not_covered", "performance_redirect"}, (
            q.id,
            a.draft_type,
        )
