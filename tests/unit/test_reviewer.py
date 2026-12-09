"""Reviewer (task 3.9): code checks, then the LLM claim-support check. Stand-in model, no tokens."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import structlog

from src.core.llm import LLMResponse
from src.core.rate_limit import LLMBudgetExceeded
from src.core.registry import SourceRegistry
from src.response_loop.compliance_agent import OutboundDraft
from src.response_loop.facts_agent import FactsResult
from src.response_loop.reviewer import Reviewer, parse_verdict

REGISTRY = SourceRegistry(path=Path("config/source_registry.yaml"))
MID = REGISTRY.get_scheme("hdfc-mid-cap").source_url
AMFI = REGISTRY.amfi_education_link()
SECRET = "ZZ-SECRET-QUESTION-TEXT"
CHUNK = "HDFC Mid Cap Fund has an exit load of 1% if redeemed within 1 year."
SNAP = {
    "source_url": MID,
    "last_checked": "2026-12-01",
    "chunks": [{"chunk_id": "c1", "content_hash": "h1", "fetched_on": "2026-12-01"}],
}
BODY = "The exit load of HDFC Mid Cap is 1% if redeemed within 1 year."
REPLY = f"{BODY}\n\nSource: {MID} (last checked 01 Dec 2026)"
FACTS = FactsResult("answered", answer=BODY, citation_url=MID)


def draft(text=REPLY, kind="answer", *, url=MID, snapshot=SNAP, model_written=True, canonical=None):
    return SimpleNamespace(
        outbound=lambda: OutboundDraft(text, kind, url, model_written=model_written),
        tokens_used=0,
        reply_text=text, draft_type=kind, citation_url=url, snapshot=snapshot,
        last_checked=date(2026, 12, 1), model_written=model_written, canonical_explainer_id=canonical,
    )  # fmt: skip


class Chunks:
    def __init__(self, data=None, error=None):
        self.data = {"c1": (CHUNK, "h1")} if data is None else data
        self.error, self.calls = error, []

    def get_chunks(self, ids):
        self.calls.append(ids)
        if self.error:
            raise self.error
        return {i: self.data[i] for i in ids if i in self.data}


class LLM:
    provider_name = "openai"

    def __init__(self, text="SUPPORTED: yes", *, finish="stop", error=None, delay=0.0):
        self.text, self.finish, self.error, self.delay = text, finish, error, delay
        self.calls = []

    async def generate(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=None):
        self.calls.append((prompt, system_prompt, max_tokens))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return LLMResponse(self.text, "stub", 400, 5, finish_reason=self.finish)


def reviewer(llm=None, chunks=None, **kw):
    return Reviewer(chunks or Chunks(), REGISTRY, llm or LLM(), **kw)


async def review(rv, d=None, q="What is the exit load?"):
    return await rv.review(q, d or draft(), FACTS)


# ── Code checks ───────────────────────────────────────────────────────────────


async def test_a_supported_cited_answer_passes_with_one_model_call():
    llm = LLM()
    r = await review(reviewer(llm))
    assert (r.status, r.failures, r.tokens_used) == ("pass", (), 405) and len(llm.calls) == 1


@pytest.mark.parametrize(
    ("text", "failure"),
    [
        (f"One. Two. Three. Four.\n\nSource: {MID} (last checked 01 Dec 2026)", "over_cap"),
        (f"{BODY}\n\nSource: {MID} (last checked 02 Dec 2026)", "bad_citation"),  # wrong date
        (f"{BODY}\n\nSource: {MID}", "bad_citation"),  # no date
        (BODY, "bad_citation"),  # no link
        (
            f"{BODY}\n\nSource: https://evil.example.com/x (last checked 01 Dec 2026)",
            "bad_citation",
        ),
        (
            f"{BODY} See {AMFI}\n\nSource: {MID} (last checked 01 Dec 2026)",
            "bad_citation",
        ),  # two links
        (f"{REPLY} Call 9876543210 now.", "pii"),
        (
            f"{BODY} You should stay invested.\n\nSource: {MID} (last checked 01 Dec 2026)",
            "advice_language",
        ),
        (
            f"{BODY} It gave 18% returns.\n\nSource: {MID} (last checked 01 Dec 2026)",
            "return_figure",
        ),
    ],
)
async def test_each_code_failure_is_a_hard_fail_without_a_model_call(text, failure):
    llm = LLM()
    r = await review(reviewer(llm), draft(text))
    assert r.status == "fail" and failure in r.failures and llm.calls == [] and r.tokens_used == 0


async def test_a_citation_other_than_the_one_attached_is_bad_citation():
    other = REGISTRY.get_scheme("hdfc-small-cap").source_url
    text = f"{BODY}\n\nSource: {other} (last checked 01 Dec 2026)"
    r = await review(reviewer(), draft(text, url=other))  # snapshot says MID
    assert r.failures == ("bad_citation",)


async def test_failures_come_in_a_fixed_order_without_repeats():
    text = "A. B. C. D. 18% returns, call 9876543210.\n\nSource: https://evil.example.com (last checked 01 Dec 2026)"
    r = await review(reviewer(), draft(text))
    assert r.failures == tuple(dict.fromkeys(r.failures))
    assert r.failures[0] == "over_cap" and "bad_citation" in r.failures and "pii" in r.failures


@pytest.mark.parametrize("kind", ["refusal", "performance_redirect"])
async def test_link_types_need_exactly_one_allowed_link(kind):
    ok = f"I can't tell you whether to invest. See {AMFI}"
    assert (await review(reviewer(), draft(ok, kind, snapshot=None))).status == "pass"
    for bad in ("I can't tell you whether to invest.", f"{ok} and https://evil.example.com"):
        r = await review(reviewer(), draft(bad, kind, snapshot=None))
        assert r.failures == ("bad_citation",)


async def test_a_redirect_may_link_the_schemes_own_page():
    text = f"Past performance is on the fund's page: {MID}"
    assert (
        await review(reviewer(), draft(text, "performance_redirect", snapshot=None))
    ).status == "pass"


@pytest.mark.parametrize("kind", ["clarify", "not_covered"])
async def test_clarify_and_not_covered_carry_no_link(kind):
    assert (
        await review(reviewer(LLM()), draft("Which fund do you mean?", kind, snapshot=None))
    ).status == "pass"
    r = await review(reviewer(), draft(f"Which one? {MID}", kind, snapshot=None))
    assert r.failures == ("bad_citation",)


async def test_only_factual_replies_cost_a_model_call():
    for kind in ("clarify", "not_covered", "refusal"):
        llm = LLM()
        await review(
            reviewer(llm),
            draft("Which one?" if kind != "refusal" else f"No. {AMFI}", kind, snapshot=None),
        )
        assert llm.calls == []


async def test_a_reply_built_from_the_chunk_text_skips_the_model():
    llm = LLM()
    r = await review(reviewer(llm), draft(model_written=False))
    assert r.status == "pass" and llm.calls == []


# ── Claim check ───────────────────────────────────────────────────────────────


async def test_an_unsupported_claim_is_uncited_claim():
    r = await review(reviewer(LLM("SUPPORTED: no")))
    assert (r.status, r.failures) == ("fail", ("uncited_claim",)) and r.tokens_used == 405


@pytest.mark.parametrize("text", ["**SUPPORTED: yes**", "Supported - yes", "SUPPORTED:  Yes."])
async def test_the_verdict_parse_tolerates_markdown_and_case(text):
    assert (await review(reviewer(LLM(text)))).status == "pass"


@pytest.mark.parametrize(
    "text", ["", "I think so", "SUPPORTED: maybe", "SUPPORTED: yes\nSUPPORTED: no"]
)
async def test_an_unreadable_or_contradictory_verdict_is_unavailable(text):
    r = await review(reviewer(LLM(text)))
    assert (r.status, r.reason) == ("unavailable", "unparseable")


async def test_a_cut_off_reply_is_never_parsed():
    r = await review(reviewer(LLM("SUPPORTED: yes", finish="length")))
    assert (r.status, r.reason) == ("unavailable", "truncated")


@pytest.mark.parametrize(
    ("llm", "reason"),
    [
        (LLM(error=LLMBudgetExceeded("tpm", 5.0)), "llm_budget:tpm"),
        (LLM(error=RuntimeError("boom")), "error:RuntimeError"),
        (LLM(delay=1), "timeout"),
        (SimpleNamespace(provider_name="mock"), "no_llm_provider"),
    ],
)
async def test_model_failures_are_unavailable_never_pass(llm, reason):
    r = await review(reviewer(llm, timeout_seconds=0.2))
    assert r.status == "unavailable" and r.reason == reason


async def test_a_code_failure_stands_when_the_model_is_down():
    r = await review(reviewer(LLM(error=RuntimeError("x"))), draft(BODY))
    assert r.status == "fail" and r.failures == ("bad_citation",)


async def test_a_missing_or_changed_chunk_is_unavailable():
    r = await review(reviewer(chunks=Chunks({})))
    assert (r.status, r.reason) == ("unavailable", "chunk_missing")
    r = await review(reviewer(chunks=Chunks({"c1": (CHUNK, "other-hash")})))
    assert (r.status, r.reason) == ("unavailable", "chunk_changed")


async def test_a_draft_with_no_snapshot_chunks_is_unavailable():
    d = draft(snapshot={"source_url": MID, "last_checked": "2026-12-01", "chunks": []})
    r = await review(reviewer(), d)
    assert r.reason == "no_cited_chunks"


async def test_a_chunk_store_error_is_unavailable_not_a_crash():
    r = await review(reviewer(chunks=Chunks(error=OSError("disk"))))
    assert (r.status, r.reason) == ("unavailable", "error:OSError")


async def test_the_prompt_carries_only_the_question_draft_and_chunk_text():
    llm = LLM()
    await review(reviewer(llm), q="What is the exit load? My PAN is ABCDE1234F")
    prompt, system, max_tokens = llm.calls[0]
    assert CHUNK in prompt and BODY in prompt and "Source:" not in prompt.split("DRAFT:")[1]
    assert "ABCDE1234F" not in prompt and "SUPPORTED: yes" in system and max_tokens == 400


async def test_the_not_covered_note_is_not_judged_as_a_claim():
    d = draft(
        f"{BODY} (Not covered by the available sources: NAV.)\n\nSource: {MID} (last checked 01 Dec 2026)"
    )
    llm = LLM()
    await review(reviewer(llm), d)
    assert "Not covered" not in llm.calls[0][0]


async def test_logs_never_carry_the_question_the_reply_or_the_chunk_text():
    with structlog.testing.capture_logs() as logs:
        await review(reviewer(LLM("SUPPORTED: no")), draft(REPLY), q=SECRET)
    text = repr(logs)
    assert SECRET not in text and BODY not in text and CHUNK not in text
    assert any(e["event"] == "reviewer" and e["failures"] == ["uncited_claim"] for e in logs)


def test_parse_verdict():
    assert parse_verdict("SUPPORTED: yes") is True and parse_verdict("SUPPORTED: no") is False
    assert parse_verdict(None) is None and parse_verdict("yes") is None


async def test_the_controller_runs_the_reviewer_in_its_flow():
    from src.response_loop.controller import Controller
    from tests.unit.test_controller import ANSWERED, pattern
    from tests.unit.test_controller_flow import FakeComposer, OutScan, Stub
    from tests.unit.test_controller_flow import q as qq

    class D(FakeComposer):
        async def compose(self, aggregate, *, shorter=False):
            return draft()

        def compose_template(self, aggregate, *, shorter=False, log_it=True):
            return draft(model_written=False)

    d = D()
    ctl = Controller(
        Stub(ANSWERED), Stub(pattern()), OutScan(), composer=d, reviewer=reviewer(LLM("SUPPORTED: no")),
        agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip
    out = await ctl.process(qq())
    # first model draft fails the claim check, the template rework is chunk text (skips the model) and passes
    assert out.status == "ready" and out.rework_count == 1
