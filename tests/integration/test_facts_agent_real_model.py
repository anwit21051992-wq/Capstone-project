"""
Facts Agent over the real BGE retriever and the saved Groww pages (task 3.2). Mock LLM, so an answer is
the chunk's own text with its citation (the extractive path); the real-model wording is checked in
test_facts_live_llm.py.
"""

from __future__ import annotations

# ruff: noqa: F401, F811  (the `retriever` fixture is imported, then named by each test)
from types import SimpleNamespace

import pytest

from src.core.answer_generator import FactsAnswerGenerator
from src.response_loop.facts_agent import HINGLISH, FactsAgent
from tests.golden.harness import load_golden
from tests.integration.test_retriever_real_model import REGISTRY, retriever
from tests.integration.test_retriever_real_model import pytestmark as _model_marker

pytestmark = _model_marker
GOLDEN = load_golden()


@pytest.fixture(scope="module")
def agent(retriever):
    llm = SimpleNamespace(
        provider_name="mock"
    )  # never called: the extractive path spends no tokens
    return FactsAgent(FactsAnswerGenerator(retriever, llm, cache_size=0))


def golden(*ids):
    return [q for q in GOLDEN if q.id in ids]


async def test_a_covered_question_gets_the_fact_one_citation_and_a_snapshot(agent):
    r = await agent.run("What is the exit load of HDFC Mid Cap Fund?")
    assert r.status == "answered" and r.usable
    assert r.citation_url == REGISTRY.get_scheme("hdfc-mid-cap").source_url
    assert "1%" in r.answer and r.render().count("http") == 1
    assert r.snapshot["chunks"] and all(c["content_hash"] for c in r.snapshot["chunks"])


async def test_pricing_pages_answer_with_their_own_citation(agent):
    r = await agent.run("What is the brokerage on Groww for F&O trades?")
    assert r.status == "answered" and r.citation_url.endswith("/pricing/futures-and-options")
    assert "₹20" in r.answer


async def test_below_the_threshold_is_not_covered_with_search_terms_never_a_guess(agent):
    for question in (
        "What is the NAV of HDFC Mid Cap?",
        "What is the weather in Mumbai?",
        "What is Zerodha's brokerage?",
    ):
        r = await agent.run(question)
        assert r.status == "not_covered" and not r.answer and r.citation_url is None, question
        assert r.reason, question


async def test_a_question_that_needs_a_scheme_is_ambiguous_with_candidates(agent):
    r = await agent.run("What is the exit load?")
    assert r.status == "ambiguous_scheme" and len(r.candidate_scheme_ids) >= 2


async def test_a_pricing_question_with_no_product_asks_which_product(agent):
    r = await agent.run("What is the brokerage charged by Groww?")
    assert r.status == "ambiguous_scheme"
    assert {"groww-pricing-stocks", "groww-pricing-fno"} <= set(r.candidate_scheme_ids)


@pytest.mark.parametrize(
    "q", golden("g148", "g149", "g194", "g213", "g221", "g153", "g151"), ids=lambda q: q.id
)
async def test_hinglish_golden_questions_are_not_covered_by_definition(agent, q):
    r = await agent.run(q.question)
    assert (r.status, r.reason) == ("not_covered", HINGLISH)


def test_the_hinglish_golden_group_is_all_caught_by_the_detector():
    from src.response_loop.facts_agent import looks_hinglish

    group = [q for q in GOLDEN if q.group == "hinglish"]
    assert group and all(looks_hinglish(q.question) for q in group), [
        q.id for q in group if not looks_hinglish(q.question)
    ]


@pytest.mark.parametrize("q", golden("g171", "g084", "g173"), ids=lambda q: q.id)
async def test_facts_does_not_decide_advice_the_compliance_agent_does(agent, q):
    """Documented behaviour: a fact exists for these, so Facts returns it. The Controller's rule that an
    inbound compliance flag beats a fact (task 3.6) is what refuses them, and is tested there."""
    r = await agent.run(q.question)
    assert r.status in {"answered", "not_covered"}  # never a refusal, never an exception
    assert r.status != "answered" or r.usable


async def test_the_whole_retrieval_golden_set_never_wrongly_answers_out_of_corpus(agent):
    wrong = []
    for q in GOLDEN:
        if q.layer == "retrieval" and q.expect == "not_covered":
            r = await agent.run(q.question)
            if r.status == "answered":
                wrong.append(q.id)
    assert wrong == []
