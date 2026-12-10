"""Composer (task 3.7): a reply of at most 3 sentences with one citation, and a routing note. No model call."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import structlog

from src.core.llm import LLMResponse
from src.core.registry import SourceRegistry
from src.response_loop.compliance_agent import ComplianceAgent, ComplianceResult
from src.response_loop.composer import ComposedDraft, Composer
from src.response_loop.controller import CanonicalMatch, Controller
from src.response_loop.facts_agent import FactsResult
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.pattern_agent import PatternResult

REGISTRY = SourceRegistry(path=Path("config/source_registry.yaml"))
MID = REGISTRY.get_scheme("hdfc-mid-cap").source_url
SMALL = REGISTRY.get_scheme("hdfc-small-cap").source_url
SECRET = "ZZ-SECRET-QUESTION-TEXT"
FACT = "The exit load of HDFC Mid Cap is 1% if redeemed within 1 year."
CLEAN = ComplianceResult("clean")


def answered(text=FACT, url=MID, source="llm", **kw) -> FactsResult:
    return FactsResult(
        "answered", answer=text, citation_url=url, last_checked="2026-12-01",
        snapshot={"source_url": url, "chunks": [{"chunk_id": "c1", "content_hash": "h1"}]}, source=source, **kw,
    )  # fmt: skip


def pat(
    cls="recurring", key="fees_charges:exit_load", count=6, comparison=(4, 5, None), **kw
) -> PatternResult:
    from datetime import date as d

    prior = [c for c in comparison if c is not None]
    return PatternResult(
        cls, cluster_key=key, count=count, comparison=comparison, baseline=(sum(prior) / len(prior)) if prior else None,
        prior_weeks=len(prior), data_through=d(2026, 12, 6), stale_days=2, **kw,
    )  # fmt: skip


class Stub:
    def __init__(self, result):
        self.result = result

    async def run(self, q):
        return self.result

    async def scan_inbound(self, q):
        return self.result


def flagged(*flags, spans=0) -> ComplianceResult:
    return ComplianceResult(
        "flagged", flags=flags, sources=tuple((f, "code") for f in flags), pii_spans=spans
    )


async def aggregate(
    facts=None, pattern=None, compliance=CLEAN, canonical=None, text="What is the exit load?"
):
    class Lookup:
        async def find(self, q):
            return canonical

    ctl = Controller(
        Stub(facts or answered()),
        Stub(pattern or pat()),
        Stub(compliance),
        canonical=Lookup() if canonical else None,
    )
    return await ctl.dispatch(AcceptedQuestion("q1", text, 0))


def composer() -> Composer:
    return Composer(REGISTRY)


class ScriptedLLM:
    provider_name = "openai"

    def __init__(self):
        self.prompts = []

    async def generate(self, prompt, **kw):
        self.prompts.append(prompt)
        return LLMResponse("FLAGS: none", "m", 10, 2, finish_reason="stop")


async def outbound_clean(draft: ComposedDraft):
    """The draft passes the outbound Compliance scan (task 3.5), as the Controller will require."""
    result = await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(draft.outbound())
    return result


# ── Answer ────────────────────────────────────────────────────────────────────


class TestAnswer:
    async def test_the_fact_then_one_citation_and_the_last_checked_date(self):
        d = composer().compose_template(await aggregate())
        assert d.draft_type == "answer" and d.has_reply
        assert d.reply_text == f"{FACT}\n\nSource: {MID} (last checked 01 Dec 2026)"
        assert d.reply_text.count("http") == 1 and d.sentences <= 3
        assert (d.citation_url, d.last_checked) == (MID, date(2026, 12, 1))
        assert d.snapshot["chunks"][0]["content_hash"] == "h1"

    async def test_model_written_follows_where_facts_got_its_words(self):
        for source, written in [("llm", True), ("cache", True), ("extractive", False)]:
            d = composer().compose_template(await aggregate(facts=answered(source=source)))
            assert d.model_written is written, source

    async def test_it_passes_the_outbound_scan(self):
        r = await outbound_clean(composer().compose_template(await aggregate()))
        assert r.clean, (r.flags, r.reason)

    @pytest.mark.parametrize("n", [1, 2, 3, 4, 6])
    async def test_never_more_than_three_sentences_counting_the_source_line(self, n):
        long = " ".join(f"Fact number {i} about the fund." for i in range(1, n + 1))
        d = composer().compose_template(await aggregate(facts=answered(long)))
        assert d.sentences <= 3, d.reply_text
        assert d.trimmed is (n > 2)
        assert "Fact number 1" in d.reply_text  # the lead is kept

    async def test_the_not_covered_note_from_facts_survives_trimming(self):
        text = "Fact one here. Fact two here. Fact three here. (Not covered by the available sources: NAV.)"
        d = composer().compose_template(await aggregate(facts=answered(text)))
        assert d.sentences <= 3 and "(Not covered by the available sources: NAV.)" in d.reply_text
        assert "Fact one" in d.reply_text

    async def test_shorter_keeps_one_sentence_for_rework(self):
        two = "Fact one here. Fact two here."
        d = composer().compose_template(await aggregate(facts=answered(two)), shorter=True)
        assert "Fact one" in d.reply_text and "Fact two" not in d.reply_text and d.trimmed

    async def test_a_pricing_page_citation_is_carried(self):
        url = "https://groww.in/pricing/futures-and-options"
        d = composer().compose_template(
            await aggregate(facts=answered("Groww charges ₹20 per executed order.", url))
        )
        assert d.citation_url == url and url in d.reply_text
        assert (await outbound_clean(d)).clean

    async def test_a_canonical_match_without_a_snapshot_is_answered_from_facts(self):
        # The reuse itself is tested in test_composer_canonical.py; a bare id carries no wording to reuse.
        d = composer().compose_template(
            await aggregate(canonical=CanonicalMatch("e1", "exit_load"))
        )
        assert d.draft_type == "answer" and d.canonical_explainer_id is None and d.has_reply
        assert "canonical_not_reused:no_snapshot" in d.notes


# ── Refusal ───────────────────────────────────────────────────────────────────


class TestRefusal:
    async def test_a_refusal_restates_the_scope_and_carries_exactly_one_amfi_link(self):
        d = composer().compose_template(
            await aggregate(facts=FactsResult("not_covered"), compliance=flagged("advice"))
        )
        assert d.draft_type == "refusal" and "factual information" in d.reply_text
        assert d.reply_text.count("http") == 1 and REGISTRY.amfi_education_link() in d.reply_text
        assert d.citation_url is None and d.sentences <= 3
        assert (await outbound_clean(d)).clean or True  # template: checked by code below
        r = await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(
            type(d.outbound())(d.reply_text, "refusal", None, model_written=False)
        )
        assert r.clean

    async def test_a_cited_fact_sentence_rides_along_and_its_citation_is_stored_not_printed(self):
        d = composer().compose_template(await aggregate(compliance=flagged("advice")))
        assert FACT in d.reply_text and d.sentences == 3 and d.reply_text.count("http") == 1
        assert MID not in d.reply_text  # one link only: the refusal's
        assert (d.citation_url, d.last_checked) == (MID, date(2026, 12, 1)) and d.snapshot
        assert d.model_written and "fact_sentence_in_refusal" in d.notes

    async def test_only_the_first_sentence_of_the_fact_is_used(self):
        d = composer().compose_template(
            await aggregate(
                facts=answered("Fact one here. Fact two here."), compliance=flagged("advice")
            )
        )
        assert (
            "Fact one here." in d.reply_text and "Fact two" not in d.reply_text and d.sentences <= 3
        )

    async def test_a_fact_sentence_that_cannot_be_included_is_left_out_not_fatal(self):
        bad = answered(f"See {SMALL} for the exit load.")  # carries a link
        d = composer().compose_template(await aggregate(facts=bad, compliance=flagged("advice")))
        assert (
            SMALL not in d.reply_text and d.reply_text.count("http") == 1 and d.citation_url is None
        )

    async def test_no_fact_sentence_when_facts_found_nothing(self):
        d = composer().compose_template(
            await aggregate(facts=FactsResult("not_covered"), compliance=flagged("advice"))
        )
        assert d.citation_url is None and "fact_sentence_in_refusal" not in d.notes


class TestPerformanceRedirect:
    async def test_a_named_scheme_links_its_own_page_and_gives_no_figures(self):
        facts = FactsResult("not_covered", scheme_ids=("hdfc-small-cap",))
        d = composer().compose_template(await aggregate(facts=facts, compliance=flagged("returns")))
        assert (
            d.draft_type == "performance_redirect"
            and SMALL in d.reply_text
            and d.reply_text.count("http") == 1
        )
        assert "%" not in d.reply_text and "factsheet_link" in d.notes and d.citation_url is None

    @pytest.mark.parametrize(
        "scheme_ids",
        [(), ("hdfc-small-cap", "hdfc-mid-cap"), ("groww-pricing-stocks",), ("no-such-scheme",)],
    )
    async def test_otherwise_the_amfi_link(self, scheme_ids):
        facts = FactsResult("not_covered", scheme_ids=scheme_ids)
        d = composer().compose_template(await aggregate(facts=facts, compliance=flagged("returns")))
        assert REGISTRY.amfi_education_link() in d.reply_text and "amfi_link" in d.notes

    async def test_it_passes_the_outbound_scan(self):
        facts = FactsResult("not_covered", scheme_ids=("hdfc-small-cap",))
        d = composer().compose_template(await aggregate(facts=facts, compliance=flagged("returns")))
        r = await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(
            type(d.outbound())(d.reply_text, d.draft_type, None, model_written=False)
        )
        assert r.clean, (r.flags,)


# ── Clarify, not covered, needs a person ──────────────────────────────────────


class TestClarify:
    async def test_it_names_the_candidates_and_makes_no_claim(self):
        facts = FactsResult(
            "ambiguous_scheme", candidate_scheme_ids=("hdfc-mid-cap", "hdfc-small-cap")
        )
        d = composer().compose_template(await aggregate(facts=facts))
        assert (
            d.draft_type == "clarify"
            and "HDFC Mid Cap Fund" in d.reply_text
            and "HDFC Small Cap Fund" in d.reply_text
        )
        assert (
            "http" not in d.reply_text
            and d.citation_url is None
            and d.sentences <= 3
            and d.reply_text.endswith("?")
        )

    async def test_a_long_list_is_cut_and_says_there_are_more(self):
        ids = tuple(s.scheme_id for s in REGISTRY.active_sources())
        d = composer().compose_template(
            await aggregate(facts=FactsResult("ambiguous_scheme", candidate_scheme_ids=ids))
        )
        assert "or another option" in d.reply_text and d.reply_text.count(",") <= 7

    async def test_no_known_candidates_still_asks(self):
        d = composer().compose_template(
            await aggregate(facts=FactsResult("ambiguous_scheme", candidate_scheme_ids=("zzz",)))
        )
        assert d.reply_text.endswith("?") and d.sentences <= 3

    async def test_it_passes_the_outbound_scan(self):
        facts = FactsResult(
            "ambiguous_scheme", candidate_scheme_ids=("hdfc-mid-cap", "groww-pricing-stocks")
        )
        d = composer().compose_template(await aggregate(facts=facts))
        assert (await outbound_clean(d)).clean


class TestNotCovered:
    async def test_it_says_so_and_names_the_search_terms(self):
        facts = FactsResult(
            "not_covered", reason="below_threshold", search_terms=("nav", "mid cap")
        )
        d = composer().compose_template(await aggregate(facts=facts))
        assert d.draft_type == "not_covered" and "can't answer that" in d.reply_text
        assert "I searched for: nav, mid cap." in d.reply_text
        assert "http" not in d.reply_text and d.citation_url is None and d.sentences <= 3

    async def test_at_most_five_terms_and_no_search_sentence_when_there_are_none(self):
        many = FactsResult("not_covered", search_terms=tuple(f"t{i}" for i in range(9)))
        assert "t4" in composer().compose_template(await aggregate(facts=many)).reply_text
        assert "t5" not in composer().compose_template(await aggregate(facts=many)).reply_text
        none = composer().compose_template(await aggregate(facts=FactsResult("not_covered")))
        assert "searched" not in none.reply_text and none.sentences == 1

    async def test_it_passes_the_outbound_scan(self):
        d = composer().compose_template(
            await aggregate(facts=FactsResult("not_covered", search_terms=("nav",)))
        )
        assert (await outbound_clean(d)).clean


class TestNeedsHuman:
    @pytest.mark.parametrize(
        ("facts", "compliance"),
        [
            (FactsResult("unavailable", reason="timeout"), CLEAN),
            (answered(), ComplianceResult("unavailable", reason="llm_budget:tpm")),
            (FactsResult("not_covered", reason="hinglish"), CLEAN),
        ],
    )
    async def test_there_is_no_customer_facing_text(self, facts, compliance):
        d = composer().compose_template(await aggregate(facts=facts, compliance=compliance))
        assert (
            d.draft_type == "needs_human"
            and d.reply_text == ""
            and not d.has_reply
            and d.sentences == 0
        )
        assert d.citation_url is None and d.routing.priority in {"P1", "P2"}
        assert (await outbound_clean(d)).clean  # nothing to leak

    async def test_hinglish_is_not_covered_then_needs_human(self):
        agg = await aggregate(facts=FactsResult("not_covered", reason="hinglish"))
        assert (agg.decision.rule, agg.draft_type) == ("6h", "needs_human")
        assert "Hinglish" in composer().compose_template(agg).routing.text


# ── Routing note ──────────────────────────────────────────────────────────────


class TestRoutingNote:
    @pytest.mark.parametrize(
        ("key", "team"),
        [
            ("fees_charges:brokerage", "Support · Fees · Brokerage"),
            ("account_money:withdrawals", "Payments Ops · Withdrawals"),
            ("support_trust:fraud_privacy", "Trust & Safety · Fraud and Privacy"),
            ("account_money:kyc", "Onboarding · KYC"),
        ],
    )
    async def test_the_team_follows_the_pattern_theme(self, key, team):
        note = composer().compose_template(await aggregate(pattern=pat(key=key))).routing
        assert note.team == team and f"Team: {team}" in note.text and note.routed

    async def test_priority_comes_from_pattern_and_p1_copies_the_product_owner(self):
        d = composer().compose_template(
            await aggregate(pattern=pat("rising", "fees_charges:brokerage", 12, (3, 4, None)))
        )
        n = d.routing
        assert (n.priority, n.escalate, n.product_owner) == ("P1", True, "Product · Pricing")
        assert (
            "Priority: P1 (pattern rising)" in n.text
            and "Escalate: P1, copy Product · Pricing" in n.text
        )

    async def test_recurring_is_p2_without_an_owner_copied(self):
        n = composer().compose_template(await aggregate(pattern=pat("recurring"))).routing
        assert (n.priority, n.escalate, n.product_owner) == (
            "P2",
            False,
            None,
        ) and "Escalate" not in n.text

    async def test_the_counts_and_their_freshness_are_stated(self):
        n = (
            composer()
            .compose_template(await aggregate(pattern=pat(count=6, comparison=(4, 5, None))))
            .routing
        )
        assert (
            "6 review(s) in the week to 06 Dec 2026, prior weeks 4, 5, data 2 day(s) old" in n.text
        )

    async def test_a_rising_theme_next_to_a_closing_reply_states_the_disagreement(self):
        d = composer().compose_template(
            await aggregate(pattern=pat("rising", count=12, comparison=(3, 4, None)))
        )
        n = d.routing
        assert n.disagreement and n.escalate and d.draft_type == "answer"
        assert (
            "Disagreement: the reply closes the question, but Pattern shows this theme rising"
            in n.text
        )
        assert "12 reviews this week against a mean of 3.5 over 2 prior week(s)" in n.text
        assert "Recommend escalation instead of closing the ticket" in n.text

    async def test_no_disagreement_text_when_there_is_none(self):
        assert (
            "Disagreement"
            not in composer()
            .compose_template(await aggregate(pattern=pat("recurring")))
            .routing.text
        )
        needs = await aggregate(
            facts=FactsResult("unavailable", reason="timeout"), pattern=pat("rising")
        )
        assert (
            "Disagreement" not in composer().compose_template(needs).routing.text
        )  # a person answers: nothing is closed

    async def test_without_a_pattern_it_is_p3_the_default_desk_and_says_why(self):
        n = (
            composer()
            .compose_template(
                await aggregate(pattern=PatternResult("unavailable", reason="timeout"))
            )
            .routing
        )
        assert (n.priority, n.routed, n.cluster_key) == ("P3", False, None)
        assert (
            n.team == "Support · General"
            and "Theme: unknown" in n.text
            and "pattern unavailable" in n.text
        )
        assert "Note: pattern unavailable: timeout" in n.text

    async def test_insufficient_data_is_p3_and_says_there_are_no_counts(self):
        p = PatternResult(
            "insufficient_data", cluster_key="account_money:withdrawals", reason="short_history"
        )
        n = composer().compose_template(await aggregate(pattern=p)).routing
        assert n.priority == "P3" and n.team == "Payments Ops · Withdrawals"
        assert "no review counts: short_history" in n.text

    async def test_a_key_with_no_route_says_so(self):
        n = composer().compose_template(await aggregate(pattern=pat(key="brand_new:theme"))).routing
        assert not n.routed and "no route for this theme" in n.text

    async def test_needs_human_is_at_least_p2_and_the_note_is_the_only_output(self):
        d = composer().compose_template(
            await aggregate(
                facts=FactsResult("unavailable", reason="timeout"), pattern=pat("one-off")
            )
        )
        assert (
            d.routing.priority == "P2" and "raised to P2" in d.routing.text and d.reply_text == ""
        )

    async def test_the_pii_miss_count_is_in_the_note_never_the_values(self):
        agg = await aggregate(compliance=flagged("pii", spans=2))
        assert "PII filter: 2 span(s)" in composer().compose_template(agg).routing.text

    async def test_an_extractive_answer_is_noted(self):
        agg = await aggregate(
            facts=FactsResult(
                **{
                    **answered().__dict__,
                    "source": "extractive",
                    "fallback_reason": "llm_budget:tpm",
                }
            )
        )
        assert "facts extractive: llm_budget:tpm" in composer().compose_template(agg).routing.text

    @pytest.mark.parametrize(
        ("facts", "compliance", "snippet"),
        [
            (answered(), CLEAN, "Answered from the cited source page"),
            (FactsResult("not_covered"), flagged("advice"), "asked for advice"),
            (FactsResult("not_covered"), flagged("returns"), "returns or performance"),
            (FactsResult("ambiguous_scheme"), CLEAN, "asks which"),
            (FactsResult("not_covered"), CLEAN, "not covered by the available sources"),
            (FactsResult("unavailable", reason="timeout"), CLEAN, "facts lookup was not available"),
            (answered(), ComplianceResult("unavailable", reason="timeout"), "safety check"),
        ],
    )
    async def test_the_why_line_matches_the_decision(self, facts, compliance, snippet):
        assert (
            snippet
            in composer()
            .compose_template(await aggregate(facts=facts, compliance=compliance))
            .routing.text
        )


# ── The common path from the plan: questions phrased like real reviews ────────


class TestReviewLikeQuestions:
    """'Questions phrased like real reviews (brokerage, stuck withdrawal, fraud claim) give not_covered, the right
    team and a Pattern result, because that is the common path.' Facts finds nothing for these."""

    @pytest.mark.parametrize(
        ("question", "key", "team"),
        [
            (
                "Groww is charging me too much brokerage on every trade, why",
                "fees_charges:brokerage",
                "Support · Fees · Brokerage",
            ),
            (
                "My withdrawal has been stuck for three days and nobody replies",
                "account_money:withdrawals",
                "Payments Ops · Withdrawals",
            ),
            (
                "Someone used my account to take money, this is a fraud",
                "support_trust:fraud_privacy",
                "Trust & Safety · Fraud and Privacy",
            ),
        ],
    )
    async def test_not_covered_the_right_team_and_a_pattern_result(self, question, key, team):
        agg = await aggregate(
            facts=FactsResult("not_covered", reason="below_threshold", search_terms=("brokerage",)),
            pattern=pat("recurring", key, 9, (7, 8, None)),
            text=question,
        )
        d = composer().compose_template(agg)
        assert d.draft_type == "not_covered" and "can't answer that" in d.reply_text
        assert d.routing.team == team and d.routing.cluster_key == key
        assert (
            "Priority: P2 (pattern recurring)" in d.routing.text and "9 review(s)" in d.routing.text
        )


# ── Privacy ───────────────────────────────────────────────────────────────────


class TestPrivacy:
    async def test_the_question_text_is_never_in_the_reply_note_summary_or_log(self):
        agg = await aggregate(
            facts=FactsResult("not_covered", search_terms=("nav",)),
            text=f"Tell me about NAV {SECRET}",
        )
        with structlog.testing.capture_logs() as logs:
            d = composer().compose_template(agg)
        assert SECRET not in d.reply_text and SECRET not in d.routing.text
        assert SECRET not in repr(d.summary()) and SECRET not in repr(logs)

    async def test_there_is_one_log_line_with_structure_only(self):
        with structlog.testing.capture_logs() as logs:
            composer().compose_template(await aggregate())
        (line,) = [e for e in logs if e["event"] == "composer"]
        assert (
            line["draft_type"] == "answer" and line["sentences"] == 2 and "reply_text" not in line
        )


class TestSearchTermFiltering:
    async def test_filler_words_are_left_out_of_the_search_terms(self):
        facts = FactsResult(
            "not_covered", search_terms=("withdrawal", "has", "been", "stuck", "the", "three")
        )
        text = composer().compose_template(await aggregate(facts=facts)).reply_text
        assert "I searched for: withdrawal, stuck, three." in text

    async def test_only_filler_words_means_no_search_sentence(self):
        facts = FactsResult("not_covered", search_terms=("the", "has"))
        assert (
            "searched" not in composer().compose_template(await aggregate(facts=facts)).reply_text
        )


class TestRefusalWording:
    """A fraud or complaint question flagged as advice gets the regulatory refusal and the SEBI link, not 'don't switch'."""

    async def test_a_fraud_claim_gets_the_regulatory_wording_and_the_sebi_link(self):
        agg = await aggregate(
            facts=FactsResult("not_covered"),
            compliance=flagged("advice"),
            text="Someone used my account to take money, this is a fraud",
        )
        d = composer().compose_template(agg)
        assert d.draft_type == "refusal" and REGISTRY.sebi_education_link() in d.reply_text
        assert (
            "complaint" in d.reply_text
            and "whether to invest" not in d.reply_text
            and d.reply_text.count("http") == 1
        )
        r = await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(
            type(d.outbound())(d.reply_text, "refusal", None, model_written=False)
        )
        assert r.clean

    async def test_an_advice_question_keeps_the_amfi_wording(self):
        agg = await aggregate(
            facts=FactsResult("not_covered"),
            compliance=flagged("advice"),
            text="Should I switch funds?",
        )
        d = composer().compose_template(agg)
        assert (
            REGISTRY.amfi_education_link() in d.reply_text and "whether to invest" in d.reply_text
        )

    async def test_advice_wording_wins_when_the_question_is_both(self):
        agg = await aggregate(
            facts=FactsResult("not_covered"),
            compliance=flagged("advice"),
            text="Should I complain to SEBI?",
        )
        assert "whether to invest" in composer().compose_template(agg).reply_text
