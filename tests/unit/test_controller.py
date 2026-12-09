"""Controller dispatch (task 3.6): parallel agents, per-agent timeouts, and the arch §8.4 decision table."""

from __future__ import annotations

import asyncio
import time
from datetime import date

import pytest
import structlog

from src.response_loop.compliance_agent import ComplianceResult
from src.response_loop.controller import (
    CLOSING_TYPES,
    START,
    TRANSITIONS,
    CanonicalMatch,
    Controller,
    decide,
    next_stage,
    priority_for,
    reachable,
    render_mermaid,
)
from src.response_loop.facts_agent import FactsResult
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.pattern_agent import PatternResult

SECRET = "ZZ-SECRET-QUESTION-TEXT"
URL = "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth"
ANSWERED = FactsResult(
    "answered", answer="The exit load is 1%.", citation_url=URL, last_checked=date(2026, 12, 1).isoformat(),
    snapshot={"source_url": URL}, source="llm", tokens_used=390,
)  # fmt: skip
NOT_COVERED = FactsResult("not_covered", reason="below_threshold")
AMBIGUOUS = FactsResult("ambiguous_scheme", candidate_scheme_ids=("hdfc-mid-cap", "hdfc-small-cap"))
FACTS_DOWN = FactsResult("unavailable", reason="timeout")
CLEAN = ComplianceResult("clean", tokens_used=640)
COMPLIANCE_DOWN = ComplianceResult("unavailable", reason="llm_budget:tpm")


def flagged(*flags, spans=0) -> ComplianceResult:
    return ComplianceResult(
        "flagged", flags=flags, sources=tuple((f, "code") for f in flags), pii_spans=spans
    )


def pattern(cls="recurring", reason=None) -> PatternResult:
    return PatternResult(
        cls, cluster_key="fees_charges:exit_load", count=6, reason=reason, tokens_used=520
    )


def question(text="What is the exit load of HDFC Mid Cap?") -> AcceptedQuestion:
    return AcceptedQuestion("q1", text, 0)


# ── Stub agents: they record exactly what they were handed ────────────────────


class Stub:
    def __init__(self, result, *, delay=0.0, error=None):
        self.result, self.delay, self.error = result, delay, error
        self.calls: list[tuple] = []

    async def _go(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.result

    async def run(self, *args, **kwargs):
        return await self._go(*args, **kwargs)

    async def scan_inbound(self, *args, **kwargs):
        return await self._go(*args, **kwargs)


def controller(facts=ANSWERED, pat=None, comp=CLEAN, **kw) -> tuple[Controller, dict[str, Stub]]:
    stubs = {
        "facts": facts if isinstance(facts, Stub) else Stub(facts),
        "pattern": pat if isinstance(pat, Stub) else Stub(pat or pattern()),
        "compliance": comp if isinstance(comp, Stub) else Stub(comp),
    }
    kw.setdefault("agent_timeout_seconds", 1.0)
    kw.setdefault("dispatch_budget_seconds", 2.0)
    return Controller(stubs["facts"], stubs["pattern"], stubs["compliance"], **kw), stubs


# ── The §8.4 rule table, one row at a time ────────────────────────────────────


class TestDecisionTable:
    @pytest.mark.parametrize(
        ("compliance", "facts", "canonical", "rule", "draft_type"),
        [
            (flagged("advice"), ANSWERED, None, "2", "refusal"),
            (flagged("advice"), NOT_COVERED, None, "2", "refusal"),
            (flagged("returns"), ANSWERED, None, "3", "performance_redirect"),
            (COMPLIANCE_DOWN, ANSWERED, None, "4a", "needs_human"),
            (CLEAN, FACTS_DOWN, None, "4", "needs_human"),
            (CLEAN, AMBIGUOUS, None, "5", "clarify"),
            (CLEAN, NOT_COVERED, None, "6", "not_covered"),
            (CLEAN, ANSWERED, CanonicalMatch("e1", "exit_load"), "7", "canonical_answer"),
            (CLEAN, ANSWERED, None, "8", "answer"),
        ],
    )
    def test_each_row(self, compliance, facts, canonical, rule, draft_type):
        d = decide(compliance, facts, canonical)
        assert (d.rule, d.draft_type) == (rule, draft_type)

    def test_a_compliance_flag_beats_a_fact_edge_case_3_7(self):
        """'Should I switch funds given the exit load?': a fact exists, the reply must still refuse."""
        d = decide(flagged("advice"), ANSWERED)
        assert (
            d.draft_type == "refusal" and d.fact_sentence_allowed
        )  # one cited sentence may ride along

    def test_a_refusal_with_nothing_from_facts_allows_no_fact_sentence(self):
        assert not decide(flagged("advice"), NOT_COVERED).fact_sentence_allowed
        assert not decide(flagged("advice"), FACTS_DOWN).fact_sentence_allowed

    def test_advice_beats_returns(self):
        assert decide(flagged("advice", "returns"), ANSWERED).draft_type == "refusal"

    def test_an_unavailable_check_is_never_clean_even_when_facts_answered(self):
        assert decide(COMPLIANCE_DOWN, ANSWERED).draft_type == "needs_human"

    def test_rule_4a_comes_before_rule_4_so_both_down_names_compliance(self):
        d = decide(COMPLIANCE_DOWN, FACTS_DOWN)
        assert d.rule == "4a" and d.reason.startswith("compliance_in_unavailable")

    def test_rule_1_continues_to_the_later_rules_and_asks_for_a_scrub(self):
        d = decide(flagged("pii", spans=1), ANSWERED)
        assert d.scrub_pii and (d.rule, d.draft_type) == ("8", "answer")
        assert decide(flagged("pii"), AMBIGUOUS).draft_type == "clarify"
        assert decide(flagged("pii"), NOT_COVERED).draft_type == "not_covered"

    def test_pii_with_advice_is_scrubbed_and_refused(self):
        d = decide(flagged("advice", "pii"), ANSWERED)
        assert d.scrub_pii and d.draft_type == "refusal"

    def test_a_clean_question_asks_for_no_scrub(self):
        assert not decide(CLEAN, ANSWERED).scrub_pii

    def test_an_answered_result_without_a_citation_is_not_stated_as_fact(self):
        no_citation = FactsResult("answered", answer="1%", citation_url=None)
        d = decide(CLEAN, no_citation)
        assert (d.rule, d.draft_type) == ("6", "not_covered")

    def test_canonical_never_applies_without_a_usable_fact(self):
        assert (
            decide(CLEAN, NOT_COVERED, CanonicalMatch("e1", "exit_load")).draft_type
            == "not_covered"
        )

    def test_every_draft_type_of_the_table_is_reachable(self):
        seen = {
            decide(c, f, k).draft_type
            for c in (CLEAN, flagged("advice"), flagged("returns"), COMPLIANCE_DOWN)
            for f in (ANSWERED, NOT_COVERED, AMBIGUOUS, FACTS_DOWN)
            for k in (None, CanonicalMatch("e", "exit_load"))
        }
        assert seen == {"refusal", "performance_redirect", "needs_human", "clarify", "not_covered",
                        "canonical_answer", "answer"}  # fmt: skip

    def test_the_table_is_deterministic(self):
        assert decide(CLEAN, ANSWERED) == decide(CLEAN, ANSWERED)


# ── Priority and the routing facts ────────────────────────────────────────────


class TestPriority:
    @pytest.mark.parametrize(
        ("classification", "priority"),
        [("rising", "P1"), ("recurring", "P2"), ("one-off", "P3")],
    )
    def test_from_the_pattern(self, classification, priority):
        assert priority_for(pattern(classification), "answer")[0] == priority

    @pytest.mark.parametrize(
        "classification", ["insufficient_data", "not_applicable", "unavailable"]
    )
    def test_without_a_pattern_it_is_p3_and_says_why(self, classification):
        p, why = priority_for(pattern(classification, reason="stale_data"), "answer")
        assert p == "P3" and classification in why and "stale_data" in why

    def test_needs_human_is_never_below_p2(self):
        p, why = priority_for(pattern("one-off"), "needs_human")
        assert p == "P2" and "raised to P2" in why
        assert priority_for(pattern("unavailable"), "needs_human")[0] == "P2"

    def test_p1_and_p2_stay_for_needs_human(self):
        assert priority_for(pattern("rising"), "needs_human")[0] == "P1"
        assert priority_for(pattern("recurring"), "needs_human")[0] == "P2"


class TestAggregateFacts:
    async def test_rising_next_to_a_closing_reply_is_a_disagreement(self):
        for facts, comp in [(ANSWERED, CLEAN), (NOT_COVERED, CLEAN), (ANSWERED, flagged("advice"))]:
            c, _ = controller(facts=facts, pat=pattern("rising"), comp=comp)
            a = await c.dispatch(question())
            assert a.disagreement and a.priority == "P1", a.draft_type

    async def test_no_disagreement_when_the_question_is_not_closed_or_not_rising(self):
        c, _ = controller(facts=AMBIGUOUS, pat=pattern("rising"))
        assert not (await c.dispatch(question())).disagreement  # clarify closes nothing
        c, _ = controller(facts=FACTS_DOWN, pat=pattern("rising"))
        assert not (await c.dispatch(question())).disagreement  # a person answers
        c, _ = controller(pat=pattern("recurring"))
        assert not (await c.dispatch(question())).disagreement
        assert "needs_human" not in CLOSING_TYPES and "clarify" not in CLOSING_TYPES

    async def test_notes_name_what_the_routing_note_must_say(self):
        c, _ = controller(
            pat=PatternResult("unavailable", reason="timeout"),
            comp=flagged("advice", "pii", spans=2),
        )
        a = await c.dispatch(question())
        assert "pii_filter_miss:2" in a.notes and a.pii_filter_misses == 2
        assert "pattern_unavailable:timeout" in a.notes and "fact_available_for_refusal" in a.notes
        assert "multiple_compliance_flags:advice,pii" in a.notes
        assert a.priority == "P3" and "pattern unavailable" in a.priority_reason

    async def test_insufficient_pattern_data_is_noted(self):
        c, _ = controller(pat=pattern("insufficient_data", reason="short_history"))
        a = await c.dispatch(question())
        assert "pattern_insufficient_data:short_history" in a.notes and a.priority == "P3"

    async def test_an_extractive_answer_is_noted(self):
        extractive = FactsResult(
            **{**ANSWERED.__dict__, "source": "extractive", "fallback_reason": "llm_budget:tpm"}
        )
        a = await controller(facts=extractive)[0].dispatch(question())
        assert "facts_extractive:llm_budget:tpm" in a.notes and a.draft_type == "answer"

    async def test_tokens_are_the_sum_of_the_three_agents(self):
        a = await controller()[0].dispatch(question())
        assert a.tokens_used == 390 + 520 + 640

    async def test_the_pii_miss_count_is_zero_when_nothing_was_flagged(self):
        a = await controller(comp=ComplianceResult("clean", pii_spans=0))[0].dispatch(question())
        assert a.pii_filter_misses == 0 and not a.decision.scrub_pii


# ── Dispatch: parallel, isolated, bounded ─────────────────────────────────────


class TestDispatch:
    async def test_the_three_agents_run_in_parallel(self):
        c, _ = controller(
            facts=Stub(ANSWERED, delay=0.3),
            pat=Stub(pattern(), delay=0.3),
            comp=Stub(CLEAN, delay=0.3),
        )
        t = time.monotonic()
        a = await c.dispatch(question())
        assert time.monotonic() - t < 0.7  # three sequential waits would be 0.9 s
        assert a.draft_type == "answer"

    async def test_each_agent_is_handed_only_the_redacted_question(self):
        c, stubs = controller()
        await c.dispatch(question("What is the exit load of HDFC Mid Cap?"))
        for name, stub in stubs.items():
            assert stub.calls == [(("What is the exit load of HDFC Mid Cap?",), {})], name

    async def test_no_agent_ever_receives_another_agents_result(self):
        c, stubs = controller()
        await c.dispatch(question())
        for stub in stubs.values():
            for args, kwargs in stub.calls:
                assert all(isinstance(a, str) for a in args) and kwargs == {}

    async def test_the_aggregate_holds_all_three_results_and_the_decision(self):
        a = await controller()[0].dispatch(question())
        assert (a.facts, a.pattern.classification, a.compliance) == (ANSWERED, "recurring", CLEAN)
        assert (a.question_id, a.draft_type, a.next_stage, a.decision.rule) == (
            "q1",
            "answer",
            "compose",
            "8",
        )
        assert set(a.agent_ms) == {"facts", "pattern", "compliance"}


class TestTimeoutsAndFailures:
    async def test_a_hung_facts_agent_is_unavailable_and_the_question_goes_to_a_person(self):
        c, _ = controller(facts=Stub(ANSWERED, delay=5), agent_timeout_seconds=0.1)
        t = time.monotonic()
        a = await c.dispatch(question())
        assert time.monotonic() - t < 1
        assert a.facts.status == "unavailable" and a.facts.reason == "timeout"
        assert (a.decision.rule, a.draft_type, a.next_stage) == ("4", "needs_human", "needs_human")

    async def test_a_hung_compliance_agent_means_a_person_never_a_draft(self):
        c, _ = controller(comp=Stub(CLEAN, delay=5), agent_timeout_seconds=0.1)
        a = await c.dispatch(question())
        assert a.compliance.status == "unavailable" and not a.compliance.clean
        assert (a.decision.rule, a.draft_type) == ("4a", "needs_human")

    async def test_a_hung_pattern_agent_lets_the_draft_continue_at_p3(self):
        c, _ = controller(pat=Stub(pattern(), delay=5), agent_timeout_seconds=0.1)
        a = await c.dispatch(question())
        assert a.pattern.classification == "unavailable" and a.draft_type == "answer"
        assert a.priority == "P3" and "pattern_unavailable:timeout" in a.notes

    async def test_all_three_timing_out_is_a_clear_state_not_a_hang_edge_case_3_5(self):
        c, _ = controller(
            facts=Stub(ANSWERED, delay=5), pat=Stub(pattern(), delay=5), comp=Stub(CLEAN, delay=5),
            agent_timeout_seconds=0.1,
        )  # fmt: skip
        t = time.monotonic()
        a = await c.dispatch(question())
        assert time.monotonic() - t < 1
        assert a.draft_type == "needs_human" and a.priority == "P2"
        assert {a.facts.status, a.pattern.classification, a.compliance.status} == {"unavailable"}

    async def test_the_overall_budget_bounds_the_wait_edge_case_3_10(self):
        """Each agent's own limit is generous; the budget for the three together is what stops the wait."""
        c, _ = controller(
            facts=Stub(ANSWERED, delay=5), comp=Stub(CLEAN, delay=0.01),
            agent_timeout_seconds=10, dispatch_budget_seconds=0.2,
        )  # fmt: skip
        t = time.monotonic()
        a = await c.dispatch(question())
        assert time.monotonic() - t < 1
        assert (
            a.facts.reason == "timeout"
            and a.compliance.clean
            and a.pattern.classification == "recurring"
        )

    async def test_a_timed_out_agent_is_not_retried_in_the_same_round(self):
        facts = Stub(ANSWERED, delay=5)
        await controller(facts=facts, agent_timeout_seconds=0.1)[0].dispatch(question())
        assert len(facts.calls) == 1

    @pytest.mark.parametrize("which", ["facts", "pattern", "compliance"])
    async def test_an_agent_that_raises_becomes_unavailable_not_an_exception(self, which):
        kw = {
            "facts" if which == "facts" else "pat" if which == "pattern" else "comp": Stub(
                None, error=RuntimeError("boom")
            )
        }
        a = await controller(**kw)[0].dispatch(question())
        statuses = {
            "facts": a.facts.status,
            "pattern": a.pattern.classification,
            "compliance": a.compliance.status,
        }
        assert statuses[which] == "unavailable"
        reason = {
            "facts": a.facts.reason,
            "pattern": a.pattern.reason,
            "compliance": a.compliance.reason,
        }[which]
        assert reason == "error:RuntimeError"

    async def test_one_agents_failure_does_not_stop_the_others(self):
        a = await controller(facts=Stub(None, error=ValueError("x")))[0].dispatch(question())
        assert a.pattern.classification == "recurring" and a.compliance.clean

    async def test_cancelling_dispatch_cancels_the_agent_calls(self):
        facts = Stub(ANSWERED, delay=5)
        c, _ = controller(facts=facts, agent_timeout_seconds=10, dispatch_budget_seconds=10)
        task = asyncio.create_task(c.dispatch(question()))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
        assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("agent:")]


class TestCanonicalPlaceholder:
    async def test_without_a_lookup_the_flow_is_normal(self):
        a = await controller()[0].dispatch(question())
        assert a.canonical is None and a.draft_type == "answer"

    async def test_a_match_makes_the_answer_canonical(self):
        class Lookup:
            async def find(self, text):
                return CanonicalMatch("e1", "exit_load")

        a = await controller(canonical=Lookup())[0].dispatch(question())
        assert (a.draft_type, a.decision.rule, a.canonical.explainer_id) == (
            "canonical_answer",
            "7",
            "e1",
        )

    async def test_a_failing_lookup_means_the_normal_flow(self):
        class Broken:
            async def find(self, text):
                raise OSError("db down")

        a = await controller(canonical=Broken())[0].dispatch(question())
        assert a.canonical is None and a.draft_type == "answer"


# ── The declared stage table ──────────────────────────────────────────────────


class TestStageTable:
    def test_every_target_is_a_declared_stage(self):
        assert all(t in TRANSITIONS for targets in TRANSITIONS.values() for t in targets)

    def test_every_stage_is_reachable_from_the_start(self):
        assert START in TRANSITIONS and reachable() == set(TRANSITIONS)

    def test_the_flow_is_intake_dispatch_aggregate_then_compose_or_a_person(self):
        assert TRANSITIONS["intake"] == ("dispatch",) and TRANSITIONS["dispatch"] == ("aggregate",)
        assert set(TRANSITIONS["aggregate"]) == {"compose", "needs_human"}
        assert TRANSITIONS["needs_human"] == ()

    @pytest.mark.parametrize(
        ("draft_type", "stage"),
        [
            ("answer", "compose"),
            ("refusal", "compose"),
            ("clarify", "compose"),
            ("needs_human", "needs_human"),
        ],
    )
    def test_next_stage_is_always_a_declared_transition_from_aggregate(self, draft_type, stage):
        assert next_stage(draft_type) == stage and stage in TRANSITIONS["aggregate"]

    def test_the_diagram_is_rendered_from_the_table(self):
        text = render_mermaid()
        assert text.startswith("flowchart TD")
        for a, targets in TRANSITIONS.items():
            for b in targets:
                assert f"{a} --> {b}" in text


# ── Logs and privacy ──────────────────────────────────────────────────────────


class TestPrivacy:
    async def test_one_log_line_with_no_question_text(self):
        c, _ = controller(comp=flagged("advice", "pii", spans=1))
        with structlog.testing.capture_logs() as logs:
            await c.dispatch(question(f"Should I invest? {SECRET}"))
        lines = [e for e in logs if e["event"] == "controller_dispatch"]
        assert len(lines) == 1 and lines[0]["draft_type"] == "refusal" and lines[0]["rule"] == "2"
        assert SECRET not in repr(logs)

    async def test_the_aggregate_never_prints_the_question(self):
        a = await controller()[0].dispatch(question(f"What is the exit load? {SECRET}"))
        assert SECRET not in repr(a) and SECRET not in repr(a.summary())
        assert a.question.endswith(SECRET)  # the Composer still receives it

    async def test_the_summary_is_plain_data(self):
        s = (await controller()[0].dispatch(question())).summary()
        assert (
            s["draft_type"] == "answer" and s["facts"] == "answered" and s["compliance"] == "clean"
        )
        assert s["priority"] == "P2" and isinstance(s["agent_ms"], dict)


class TestHinglishRule:
    """Open decision 2 (default): a Hinglish question is not_covered, then needs_human."""

    def test_rule_6h_sends_it_to_a_person(self):
        d = decide(CLEAN, FactsResult("not_covered", reason="hinglish"))
        assert (d.rule, d.draft_type, d.reason) == ("6h", "needs_human", "facts:hinglish")

    def test_other_not_covered_reasons_are_still_not_covered(self):
        assert (
            decide(CLEAN, FactsResult("not_covered", reason="below_threshold")).draft_type
            == "not_covered"
        )

    def test_advice_still_beats_it(self):
        assert (
            decide(flagged("advice"), FactsResult("not_covered", reason="hinglish")).draft_type
            == "refusal"
        )

    async def test_it_is_a_person_at_p2_at_least(self):
        c, _ = controller(
            facts=FactsResult("not_covered", reason="hinglish"), pat=pattern("one-off")
        )
        a = await c.dispatch(question("HDFC Small Cap ka fund manager kaun hai?"))
        assert (a.draft_type, a.next_stage, a.priority) == ("needs_human", "needs_human", "P2")
