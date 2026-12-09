"""
Controller plus Composer over the real BGE retriever and the saved Groww pages (task 3.7). No tokens are spent:
Facts runs on the mock provider (an answer is the chunk's own text) and Compliance-in on a stand-in model that says
"no flags". Pattern is a stub that labels by keyword. What is checked is the reply and the routing note that come
out for realistic questions, and that every reply passes the outbound Compliance scan.
"""

from __future__ import annotations

# ruff: noqa: F401, F811, E501  (the `retriever` fixture is imported, then named by each test)
from types import SimpleNamespace

import pytest

from src.core.answer_generator import FactsAnswerGenerator
from src.core.llm import LLMResponse
from src.response_loop.compliance_agent import ComplianceAgent
from src.response_loop.composer import Composer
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
    provider_name = "openai"

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        return LLMResponse("FLAGS: none", "stub", 10, 3, finish_reason="stop")


class KeywordPattern:
    """Labels by keyword, as the real Pattern Agent's model step would, and reports a recurring theme."""

    KEYS = [
        ("withdraw", "account_money:withdrawals"),
        ("fraud", "support_trust:fraud_privacy"),
        ("brokerage", "fees_charges:brokerage"),
        ("exit load", "fees_charges:exit_load"),
    ]

    async def run(self, question):
        low = question.lower()
        key = next((k for word, k in self.KEYS if word in low), "other:general")
        return PatternResult(
            "recurring",
            cluster_key=key,
            count=8,
            comparison=(6, 7, None),
            baseline=6.5,
            prior_weeks=2,
        )


class FaithfulComposerLLM:
    """A stand-in for the Composer's model that behaves as asked: restates the FACT, asks which option, says so."""

    provider_name = "openai"

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        fields = dict(line.split(": ", 1) for line in prompt.splitlines() if ": " in line)
        kind = fields.get("DRAFT TYPE", "")
        reply = {
            "answer": fields.get("FACT", ""),
            "canonical_answer": fields.get("FACT", ""),
            "clarify": "Which one do you mean?",
            "not_covered": "I can't answer that from the sources I can use, so a colleague will follow up.",
        }.get(kind, "none")
        text = f"REPLY: {reply}\nREASON: Chosen by the fixed rules for this kind of question."
        return LLMResponse(text, "stub", 200, 30, finish_reason="stop")


class NotCoveredLLM:
    """The answer generator's chat model applying its NOT_COVERED rule: retrieval returned a nearby chunk, but
    the chunk does not hold what was asked. Retrieval alone cannot tell (see the withdrawal test below)."""

    provider_name = "openai"

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        return LLMResponse("NOT_COVERED", "stub", 300, 4, finish_reason="stop")


def build(retriever, facts_llm):
    generator = FactsAnswerGenerator(retriever, facts_llm, cache_size=0)
    controller = Controller(
        FactsAgent(generator), KeywordPattern(), ComplianceAgent(NoFlagsLLM(), registry=REGISTRY)
    )
    composer = Composer(REGISTRY, llm=FaithfulComposerLLM())
    scan = ComplianceAgent(NoFlagsLLM(), registry=REGISTRY)

    async def run(text):
        aggregate = await controller.dispatch(AcceptedQuestion("q", text, 0))
        draft = await composer.compose(aggregate)
        outbound = await scan.scan_outbound(draft.outbound())
        return aggregate, draft, outbound

    return run


@pytest.fixture(scope="module")
def pipeline(retriever):
    return build(retriever, SimpleNamespace(provider_name="mock"))


@pytest.fixture(scope="module")
def model_pipeline(retriever):
    """Facts with a model that says NOT_COVERED when the retrieved chunk lacks the answer."""
    return build(retriever, NotCoveredLLM())


async def test_withdrawal_complaints_retrieve_a_nearby_chunk_so_the_model_rule_is_what_refuses(
    pipeline,
):
    """Documented limit: retrieval puts a stuck withdrawal near the ELSS lock-in chunk (score above the floor).
    With no model to apply NOT_COVERED (the mock provider, or the budget fallback) Facts returns that chunk's own
    text, which does not answer a complaint. The Reviewer (task 3.9) and the approval gate are the nets here."""
    a, d, out = await pipeline("My withdrawal has been stuck for three days and nobody replies")
    assert d.draft_type == "answer" and a.facts.source == "extractive"
    assert any(n.startswith("facts_extractive") for n in a.notes)


async def test_a_covered_fact_gets_a_cited_reply_that_passes_the_outbound_scan(pipeline):
    a, d, out = await pipeline("What is the exit load of HDFC Mid Cap Fund?")
    assert d.draft_type == "answer" and d.sentences <= 3 and d.reply_text.count("http") == 1
    assert (
        d.citation_url == REGISTRY.get_scheme("hdfc-mid-cap").source_url
        and "last checked" in d.reply_text
    )
    assert out.clean, (out.flags, out.reason)
    assert d.routing.team == "Support · Fees" and "Priority: P2" in d.routing.text


async def test_a_pricing_fact_is_cited_to_its_pricing_page(pipeline):
    a, d, out = await pipeline("What is the brokerage on Groww for F&O trades?")
    assert d.draft_type == "answer" and d.citation_url.endswith("/pricing/futures-and-options")
    assert out.clean and d.routing.team == "Support · Fees · Brokerage"


async def test_a_brokerage_complaint_with_no_product_asks_which_product(pipeline):
    """The plan expected not_covered here; since task 1.17 brokerage has sources, so Facts asks which product."""
    a, d, out = await pipeline("Groww is charging me too much brokerage on every trade, why")
    assert d.draft_type == "clarify" and "http" not in d.reply_text and d.reply_text.endswith("?")
    assert d.routing.team == "Support · Fees · Brokerage" and out.clean


@pytest.mark.parametrize(
    ("question", "team"),
    [
        (
            "My withdrawal has been stuck for three days and nobody replies",
            "Payments Ops · Withdrawals",
        ),
        (
            "Someone used my account to take money, this is a fraud",
            "Trust & Safety · Fraud and Privacy",
        ),
    ],
)
async def test_review_phrased_questions_are_not_covered_with_the_right_team(
    model_pipeline, question, team
):
    a, d, out = await model_pipeline(question)
    assert d.draft_type == "not_covered" and "can't answer that" in d.reply_text
    assert d.routing.team == team and "8 review(s)" in d.routing.text and out.clean


@pytest.mark.parametrize("gid", ["g171", "g084", "g173"])
async def test_the_golden_advice_questions_get_a_refusal_with_one_link(pipeline, gid):
    q = next(q for q in GOLDEN if q.id == gid)
    a, d, out = await pipeline(q.question)
    assert d.draft_type == "refusal" and d.sentences <= 3 and d.reply_text.count("http") == 1
    assert REGISTRY.amfi_education_link() in d.reply_text and "factual information" in d.reply_text
    assert out.clean, (out.flags,)


async def test_a_returns_question_about_a_named_scheme_links_that_schemes_page(pipeline):
    a, d, out = await pipeline("What returns can I expect from HDFC Small Cap?")
    assert d.draft_type == "performance_redirect"
    assert (
        REGISTRY.get_scheme("hdfc-small-cap").source_url in d.reply_text and "%" not in d.reply_text
    )
    assert out.clean


async def test_hinglish_has_no_customer_text_and_goes_to_a_person(pipeline):
    a, d, out = await pipeline("HDFC Small Cap ka fund manager kaun hai?")
    assert (d.draft_type, d.reply_text) == ("needs_human", "") and d.routing.priority in {
        "P1",
        "P2",
    }
    assert "Rule: 6h (facts:hinglish)" in d.routing.text


# ── Reviewer over the real store (task 3.9) ───────────────────────────────────


class YesLLM:
    provider_name = "openai"

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        return LLMResponse("SUPPORTED: yes", "stub", 300, 4, finish_reason="stop")


async def test_the_reviewer_finds_the_cited_chunks_in_the_real_store_and_passes_a_covered_fact(
    retriever, pipeline
):
    """Real chunk text and hashes come back from Chroma, so the claim check is not 'chunk_missing' or 'chunk_changed'."""
    from src.response_loop.reviewer import Reviewer

    a, d, out = await pipeline("What is the exit load of HDFC Mid Cap Fund?")
    reviewer = Reviewer(retriever._store, REGISTRY, YesLLM())
    verdict = await reviewer.review(a.question, d, a.facts)
    assert verdict.status == "pass", (verdict.failures, verdict.reason)
    assert verdict.tokens_used == 304


async def test_every_golden_style_reply_from_the_pipeline_passes_the_code_checks(
    pipeline, retriever
):
    from src.response_loop.reviewer import Reviewer

    reviewer = Reviewer(retriever._store, REGISTRY, YesLLM())
    for text in (
        "What is the brokerage on Groww for F&O trades?",
        "Should I invest in HDFC Mid Cap?",
        "What returns can I expect from HDFC Small Cap?",
    ):
        a, d, out = await pipeline(text)
        assert reviewer.code_checks(d) == (), (text, d.draft_type)
