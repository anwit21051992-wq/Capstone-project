"""Controller post-compose flow (task 3.8): Compliance-out, Reviewer, one rework, caps, trace."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest
import structlog

from src.response_loop.compliance_agent import ComplianceResult, OutboundDraft
from src.response_loop.controller import (
    MAX_REFINEMENTS,
    MAX_REWORKS,
    REWORK_ACTION,
    TRANSITIONS,
    Controller,
    NoReviewer,
    ReviewResult,
    failures_of,
    reachable,
    refinement_allowed,
)
from src.response_loop.facts_agent import FactsResult
from src.response_loop.intake import AcceptedQuestion
from tests.unit.test_controller import (
    ANSWERED,
    CLEAN,
    COMPLIANCE_DOWN,
    FACTS_DOWN,
    URL,
    Stub,
    pattern,
)

SECRET = "ZZ-SECRET-QUESTION-TEXT"


@dataclass
class Draft:
    draft_type: str
    reply_text: str
    kind: str = "model"
    tokens_used: int = 450
    fallback_reason: str | None = None

    @property
    def composer_source(self):
        return self.kind

    def outbound(self):
        return OutboundDraft(self.reply_text, self.draft_type, URL, model_written=True)


class FakeComposer:
    def __init__(self, *, text="The exit load is 1%.", error=None):
        self.text, self.error = text, error
        self.calls: list[tuple[str, bool]] = []

    async def compose(self, aggregate, *, shorter=False):
        self.calls.append(("model", shorter))
        if self.error:
            raise self.error
        return Draft(aggregate.draft_type, self.text)

    def compose_template(self, aggregate, *, shorter=False, log_it=True):
        self.calls.append(("template", shorter))
        return Draft(aggregate.draft_type, "template reply", "template", 0)


class OutScan(Stub):
    """The agent stub with an outbound scan that answers from a queue of results."""

    def __init__(self, inbound=CLEAN, outs=(CLEAN,), *, delay=0.0):
        super().__init__(inbound)
        self.outs, self.out_calls, self.out_delay = list(outs), [], delay

    async def scan_outbound(self, draft):
        self.out_calls.append(draft)
        if self.out_delay:
            await asyncio.sleep(self.out_delay)
        return self.outs.pop(0) if len(self.outs) > 1 else self.outs[0]


class Rev:
    def __init__(self, *results, error=None):
        self.results, self.calls, self.error = list(results), [], error

    async def review(self, question, draft, facts):
        self.calls.append((question, draft, facts))
        if self.error:
            raise self.error
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def out_flagged(*flags):
    return ComplianceResult("flagged", flags=flags, mode="outbound")


PASS = ReviewResult("pass", tokens_used=300)


def build(*, facts=ANSWERED, outs=(CLEAN,), reviewer=None, composer=None, inbound=CLEAN, **kw):
    comp = OutScan(inbound, outs)
    composer = composer or FakeComposer()
    ctl = Controller(
        Stub(facts) if not isinstance(facts, Stub) else facts,
        Stub(pattern()),
        comp,
        composer=composer,
        reviewer=reviewer or Rev(PASS),
        agent_timeout_seconds=1.0,
        dispatch_budget_seconds=2.0,
        **kw,
    )
    return ctl, comp, composer


def q(text="What is the exit load of HDFC Mid Cap?"):
    return AcceptedQuestion("q1", text, 0)


async def test_a_clean_draft_goes_to_the_approval_gate_with_no_rework():
    ctl, comp, composer = build()
    out = await ctl.process(q())
    assert (out.status, out.rework_count, out.failures, out.sendable) == ("ready", 0, (), True)
    assert out.incomplete_checks == () and len(comp.out_calls) == 1 and len(composer.calls) == 1


async def test_tokens_are_summed_across_every_stage():
    ctl, _, _ = build()
    out = await ctl.process(q())
    # facts 390 + pattern 520 + compliance-in 640 + composer 450 + review 300 (outbound stub reports 0 for CLEAN? 640)
    assert out.tokens_used == 390 + 520 + 640 + 450 + 640 + 300


async def test_needs_human_skips_every_scan():
    ctl, comp, _ = build(facts=FACTS_DOWN)
    out = await ctl.process(q())
    assert out.status == "needs_human" and comp.out_calls == [] and not out.sendable


async def test_compliance_in_unavailable_is_needs_human_not_a_draft():
    ctl, comp, _ = build(inbound=COMPLIANCE_DOWN)
    out = await ctl.process(q())
    assert out.status == "needs_human" and comp.out_calls == []


async def test_an_outbound_flag_triggers_one_rework_then_passes():
    ctl, comp, composer = build(outs=(out_flagged("advice"), CLEAN))
    out = await ctl.process(q())
    assert out.status == "ready" and out.rework_count == 1
    assert composer.calls == [("model", False), ("template", False)]
    assert len(comp.out_calls) == 2


async def test_an_outbound_flag_skips_the_reviewer_call():
    rev = Rev(PASS)
    ctl, _, _ = build(outs=(out_flagged("returns"), out_flagged("returns")), reviewer=rev)
    out = await ctl.process(q())
    assert rev.calls == [] and out.status == "flagged"


async def test_a_second_hard_fail_is_flagged_and_unsendable_whatever_component_fails():
    # outbound passes both times; the Reviewer fails both times
    rev = Rev(ReviewResult("fail", ("uncited_claim",)))
    ctl, _, composer = build(reviewer=rev)
    out = await ctl.process(q())
    assert (out.status, out.rework_count, out.sendable) == ("flagged", MAX_REWORKS, False)
    assert out.failures == ("uncited_claim",) and len(composer.calls) == 2


async def test_outbound_fail_then_reviewer_fail_is_still_one_rework():
    rev = Rev(ReviewResult("fail", ("bad_citation",)))
    ctl, _, _ = build(outs=(out_flagged("advice"), CLEAN), reviewer=rev)
    out = await ctl.process(q())
    assert out.status == "flagged" and out.rework_count == 1
    assert out.failures == ("bad_citation",)


async def test_uncited_claim_reruns_facts_then_composes():
    facts = Stub(ANSWERED)
    rev = Rev(ReviewResult("fail", ("uncited_claim",)), PASS)
    ctl, _, composer = build(facts=facts, reviewer=rev)
    out = await ctl.process(q())
    assert out.status == "ready" and len(facts.calls) == 2
    assert any(e.agent == "facts" and e.detail == "rework" for e in out.trace)


async def test_rerunning_facts_can_leave_nothing_to_say():
    class Flip(Stub):
        async def run(self, *a, **k):
            self.calls.append(a)
            return ANSWERED if len(self.calls) == 1 else FACTS_DOWN

    rev = Rev(ReviewResult("fail", ("uncited_claim",)))
    ctl, _, _ = build(facts=Flip(None), reviewer=rev)
    out = await ctl.process(q())
    assert out.status == "needs_human" and out.rework_count == 1


async def test_over_cap_recomposes_shorter():
    rev = Rev(ReviewResult("fail", ("over_cap",)), PASS)
    ctl, _, composer = build(reviewer=rev)
    await ctl.process(q())
    assert composer.calls[-1] == ("template", True)


async def test_the_reviewer_unavailable_is_not_a_fail_but_never_clean():
    ctl, _, _ = build(reviewer=NoReviewer())
    out = await ctl.process(q())
    assert out.status == "ready" and out.incomplete_checks == ("reviewer_unavailable",)


async def test_compliance_out_unavailable_is_not_a_fail_but_never_clean():
    down = ComplianceResult("unavailable", reason="llm_budget:tpm", mode="outbound")
    ctl, _, _ = build(outs=(down,))
    out = await ctl.process(q())
    assert out.status == "ready" and "compliance_out_unavailable" in out.incomplete_checks
    assert out.rework_count == 0


async def test_a_raising_reviewer_is_unavailable_not_a_crash():
    ctl, _, _ = build(reviewer=Rev(error=RuntimeError("boom")))
    out = await ctl.process(q())
    assert out.status == "ready" and out.incomplete_checks == ("reviewer_unavailable",)


async def test_a_raising_composer_falls_back_to_the_template():
    ctl, _, composer = build(composer=FakeComposer(error=RuntimeError("boom")))
    out = await ctl.process(q())
    assert out.status == "ready" and out.draft.composer_source == "template"
    assert next(e for e in out.trace if e.agent == "composer").status == "error"


async def test_a_slow_outbound_scan_times_out_to_unavailable():
    ctl, comp, _ = build()
    comp.out_delay = 3
    out = await ctl.process(q())
    assert "compliance_out_unavailable" in out.incomplete_checks
    assert next(e for e in out.trace if e.agent == "compliance_out").status == "timeout"


async def test_the_reviewer_gets_only_the_question_draft_and_facts():
    rev = Rev(PASS)
    ctl, _, _ = build(reviewer=rev)
    await ctl.process(q("Exit load of HDFC Mid Cap?"))
    question, draft, facts = rev.calls[0]
    assert question == "Exit load of HDFC Mid Cap?" and isinstance(facts, FactsResult)


async def test_process_without_a_composer_is_a_programming_error():
    ctl = Controller(Stub(ANSWERED), Stub(pattern()), OutScan())
    with pytest.raises(RuntimeError):
        await ctl.process(q())


# ── Trace and privacy ─────────────────────────────────────────────────────────


async def test_the_trace_has_every_agent_once_per_round_with_a_hash_not_the_text():
    ctl, _, _ = build(outs=(out_flagged("advice"), CLEAN))
    out = await ctl.process(q(SECRET))
    first = [e.agent for e in out.trace if e.round == 0]
    assert first == ["facts", "pattern", "compliance_in", "composer", "compliance_out", "reviewer"][
        :3
    ] + [
        "composer",
        "compliance_out",
    ]
    assert {e.round for e in out.trace} == {0, 1}
    assert all(SECRET not in repr(e) and len(e.input_hash) == 16 for e in out.trace)
    assert len({e.input_hash for e in out.trace}) == 1


async def test_agent_timeouts_show_in_the_trace():
    ctl, _, _ = build(facts=Stub(ANSWERED, delay=5))
    out = await ctl.process(q())
    assert next(e for e in out.trace if e.agent == "facts").status == "timeout"


async def test_logs_never_carry_the_question_or_the_reply():
    ctl, _, _ = build(composer=FakeComposer(text="REPLY-SECRET-TEXT"))
    with structlog.testing.capture_logs() as logs:
        await ctl.process(q(SECRET))
    assert "ZZ-SECRET" not in repr(logs) and "REPLY-SECRET" not in repr(logs)
    assert any(e["event"] == "controller_process" for e in logs)


# ── Pure helpers and the stage table ──────────────────────────────────────────


def test_every_failure_type_has_a_rework_action():
    for failure in (
        "uncited_claim",
        "advice_language",
        "return_figure",
        "pii",
        "over_cap",
        "bad_citation",
    ):
        assert failure in REWORK_ACTION


def test_failures_map_outbound_flags_to_reviewer_types_without_repeats():
    assert failures_of(out_flagged("advice", "uncited", "advice"), None) == (
        "advice_language",
        "uncited_claim",
    )
    assert failures_of(CLEAN, ReviewResult("fail", ("over_cap",))) == ("over_cap",)
    assert failures_of(CLEAN, ReviewResult("pass")) == ()
    assert failures_of(None, ReviewResult("unavailable")) == ()


def test_refinement_cap_refuses_the_sixth_round():
    assert [refinement_allowed(n) for n in range(0, 8)] == [False] + [True] * MAX_REFINEMENTS + [
        False,
        False,
    ]


def test_stage_table_is_closed_and_every_stage_is_reachable():
    declared = set(TRANSITIONS)
    assert {t for ts in TRANSITIONS.values() for t in ts} <= declared
    assert reachable() == declared
    for terminal in ("ready", "flagged", "needs_human"):
        assert TRANSITIONS[terminal] == ()
