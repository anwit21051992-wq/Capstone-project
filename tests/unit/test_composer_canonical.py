"""Composer canonical reuse (task 4.7): the explainer's own wording and links, never stretched to what it
does not cover, with the links re-checked against the allowlist at reuse time."""

from __future__ import annotations

from datetime import date

import pytest

from src.core.llm import LLMResponse
from src.response_loop.compliance_agent import ComplianceAgent, OutboundDraft
from src.response_loop.composer import Composer
from src.response_loop.controller import CanonicalMatch, Controller, decide
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.reviewer import Reviewer
from tests.unit.test_composer import (
    CLEAN,
    FACT,
    MID,
    REGISTRY,
    SMALL,
    ScriptedLLM,
    Stub,
    answered,
    flagged,
    pat,
)
from tests.unit.test_controller_flow import OutScan

CHECKED = date(2026, 11, 20)
BULLETS = (
    "- HDFC Mid Cap has an exit load of 1% if redeemed within 1 year.\n"
    "- HDFC Small Cap has an exit load of 1% if redeemed within 1 year."
)


def match(content=BULLETS, links=(MID, SMALL), last_checked=CHECKED, id_="e1") -> CanonicalMatch:
    return CanonicalMatch(id_, "exit_load", content, tuple(links), last_checked)


async def agg(canonical=None, facts=None, compliance=CLEAN, text="What is the exit load?"):
    class Lookup:
        async def find(self, q):
            return canonical

    ctl = Controller(
        Stub(facts or answered()),
        Stub(pat()),
        Stub(compliance),
        canonical=Lookup() if canonical else None,
    )
    return await ctl.dispatch(AcceptedQuestion("q1", text, 0))


class NoModel:
    """A client that is never called: the Composer sees provider 'mock' and uses its template."""

    provider_name = "mock"

    async def generate(self, *a, **k):
        raise AssertionError("a unit test must not call a model")


def composer(llm=None) -> Composer:
    return Composer(REGISTRY, llm=llm or NoModel())


# ── the reuse ────────────────────────────────────────────────────────────────


class TestReuse:
    async def test_the_reply_is_the_explainers_wording_with_its_own_links_and_date(self):
        d = composer().compose_template(await agg(match()))
        assert d.draft_type == "canonical_answer" and d.canonical_explainer_id == "e1"
        body, source = d.reply_text.split("\n\n")
        assert body == (
            "HDFC Mid Cap has an exit load of 1% if redeemed within 1 year. "
            "HDFC Small Cap has an exit load of 1% if redeemed within 1 year."
        )
        assert source == f"Sources: {MID} | {SMALL} (last checked 20 Nov 2026)"
        assert d.sentences <= 3
        assert (d.citation_url, d.citation_urls, d.last_checked) == (MID, (MID, SMALL), CHECKED)
        assert (
            d.snapshot["source_links"] == [MID, SMALL]
            and d.snapshot["canonical_explainer_id"] == "e1"
        )
        assert "canonical_reuse" in d.notes and d.composer_source == "template"

    async def test_one_link_is_shown_with_the_singular_label(self):
        d = composer().compose_template(await agg(match("- Only one fact.", links=(MID,))))
        assert d.reply_text == f"Only one fact.\n\nSource: {MID} (last checked 20 Nov 2026)"

    async def test_the_routing_note_shows_which_explainer_was_used(self):
        d = composer().compose_template(await agg(match()))
        assert "Canonical explainer: e1 (exit_load)" in d.routing.text

    async def test_the_reply_never_carries_the_internal_id(self):
        d = composer().compose_template(await agg(match(id_="e-secret-id")))
        assert "e-secret-id" not in d.reply_text

    async def test_a_long_explainer_is_cut_to_the_cap_and_keeps_both_links(self):
        content = "\n".join(f"- HDFC Mid Cap fact number {i} stays the same." for i in range(5))
        d = composer().compose_template(await agg(match(content)))
        assert d.sentences <= 3 and d.trimmed
        assert MID in d.reply_text and SMALL in d.reply_text

    async def test_facts_not_covered_note_rides_along_within_the_cap(self):
        facts = answered(f"{FACT} (Not covered by the available sources: NAV.)")
        d = composer().compose_template(await agg(match(), facts=facts))
        assert d.reply_text.count("(Not covered by the available sources: NAV.)") == 1
        assert d.sentences <= 3 and d.canonical_explainer_id == "e1"

    async def test_shorter_asks_for_one_sentence(self):
        d = composer().compose_template(await agg(match()), shorter=True)
        assert d.reply_text.split("\n\n")[0].count("HDFC") == 1 and d.sentences == 2

    async def test_the_draft_is_checked_clean_by_both_the_outbound_scan_and_the_reviewer(self):
        d = composer().compose_template(await agg(match()))
        scan = await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(d.outbound())
        assert scan.clean
        verdict = await Reviewer(None, REGISTRY).review("q", d, answered())
        assert (
            verdict.status == "pass"
        )  # no chunk source needed: the explainer's wording is not re-judged


# ── what the explainer does not cover ────────────────────────────────────────


class TestCoverage:
    async def test_a_page_the_explainer_does_not_cite_is_answered_from_facts(self):
        facts = answered(
            "The exit load of HDFC Large Cap is 2%.",
            url=REGISTRY.get_scheme("hdfc-large-cap").source_url,
        )
        a = await agg(match(), facts=facts)
        assert (a.draft_type, a.decision.rule) == ("answer", "8")
        assert "canonical_not_covering:exit_load" in a.notes
        d = composer().compose_template(a)
        assert d.canonical_explainer_id is None and d.citation_urls == (facts.citation_url,)
        assert d.reply_text.count("http") == 1 and "2%" in d.reply_text
        assert "does not cover this page" in d.routing.text

    def test_decide_uses_the_explainer_only_when_it_covers_facts_page(self):
        covering = match(links=(MID,))
        assert decide(CLEAN, answered(), covering).draft_type == "canonical_answer"
        other = answered(url=SMALL)
        assert decide(CLEAN, other, covering).draft_type == "answer"

    def test_a_bare_match_with_no_snapshot_is_trusted_as_before(self):
        assert (
            decide(CLEAN, answered(), CanonicalMatch("e1", "exit_load")).draft_type
            == "canonical_answer"
        )

    async def test_an_advice_question_that_matched_never_uses_the_explainer(self):
        a = await agg(match(), compliance=flagged("advice"))
        d = composer().compose_template(a)
        assert d.draft_type == "refusal" and d.canonical_explainer_id is None


# ── re-checks at reuse time (edge-cases 4.10 and 4.8) ────────────────────────


class TestFallbacks:
    @pytest.mark.parametrize(
        ("kw", "why"),
        [
            ({"links": (MID, "https://example.com/not-on-the-allowlist")}, "link_not_allowed"),
            (
                {"content": "- You should invest in this fund for the best returns."},
                "wording_flagged",
            ),
            ({"content": "- See https://example.com for the exit load."}, "wording_flagged"),
            ({"last_checked": None}, "no_snapshot"),
            ({"links": ()}, "no_snapshot"),
            ({"content": "  "}, "no_snapshot"),
        ],
    )
    async def test_an_unusable_explainer_falls_back_to_facts_answer(self, kw, why):
        # ``covers`` trusts a match with no links, so only the Composer's own checks decide here.
        a = await agg(match(**kw))
        d = composer().compose_template(a)
        assert d.draft_type == "answer" and d.canonical_explainer_id is None
        assert f"canonical_not_reused:{why}" in d.notes
        assert d.reply_text == f"{FACT}\n\nSource: {MID} (last checked 01 Dec 2026)"
        assert f"not reused ({why})" in d.routing.text

    async def test_a_link_that_left_the_allowlist_after_publishing_is_caught(self):
        # The explainer was fine when published; the registry changed since (edge-case 4.10).
        class Narrow:
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def is_citation_allowed(self, url):
                return url != SMALL and self.inner.is_citation_allowed(url)

        c = Composer(Narrow(REGISTRY))
        d = c.compose_template(await agg(match()))
        assert d.draft_type == "answer" and "canonical_not_reused:link_not_allowed" in d.notes


# ── the model call ───────────────────────────────────────────────────────────


class TestModel:
    async def test_the_model_words_the_reason_only_never_the_reply(self):
        class LLM:
            provider_name = "openai"
            prompts: list[str] = []

            async def generate(self, prompt, **kw):
                self.prompts.append(prompt)
                return LLMResponse(
                    "REPLY: You should buy this fund.\nREASON: Reused the published explainer.",
                    "m", 30, 20, finish_reason="stop",
                )  # fmt: skip

        llm = LLM()
        d = await composer(llm).compose(await agg(match()))
        assert d.reply_text == composer().compose_template(await agg(match())).reply_text
        assert "buy this fund" not in d.reply_text
        assert "Why: Reused the published explainer." in d.routing.text
        assert "No reply is needed" in llm.prompts[0] and d.canonical_explainer_id == "e1"
        assert "Canonical explainer: e1" in d.routing.text  # still shown after the model's reason

    async def test_without_a_model_the_template_reuse_stands(self):
        d = await composer().compose(await agg(match()))  # the mock provider
        assert d.draft_type == "canonical_answer" and d.fallback_reason == "no_llm_provider"


# ── citation rules for a canonical reuse ─────────────────────────────────────


def out(text, urls=(MID, SMALL)):
    return OutboundDraft(
        text, "canonical_answer", urls[0], model_written=False, citation_urls=tuple(urls)
    )


class TestCitationRules:
    TEXT = f"HDFC Mid Cap has an exit load of 1%.\n\nSources: {MID} | {SMALL} (last checked 20 Nov 2026)"

    async def scan(self, draft):
        return await ComplianceAgent(ScriptedLLM(), registry=REGISTRY).scan_outbound(draft)

    async def test_the_explainers_two_links_pass(self):
        assert (await self.scan(out(self.TEXT))).clean

    async def test_a_link_that_is_not_the_explainers_is_a_bad_citation(self):
        text = self.TEXT.replace(SMALL, REGISTRY.get_scheme("hdfc-large-cap").source_url)
        r = await self.scan(out(text))
        assert "bad_citation" in r.flags

    async def test_the_same_link_twice_is_a_bad_citation(self):
        r = await self.scan(out(self.TEXT.replace(SMALL, MID)))
        assert "bad_citation" in r.flags

    async def test_a_reply_with_no_link_is_uncited(self):
        r = await self.scan(out("HDFC Mid Cap has an exit load of 1%."))
        assert "uncited" in r.flags

    async def test_two_links_without_the_canonical_allowance_still_fail(self):
        plain = OutboundDraft(self.TEXT, "answer", MID, model_written=False)
        assert "bad_citation" in (await self.scan(plain)).flags

    def snapshot(self, **kw):
        base = {
            "source_url": MID, "source_links": [MID, SMALL], "last_checked": "2026-11-20",
            "canonical_explainer_id": "e1", "chunks": [],
        }  # fmt: skip
        return base | kw

    def review_draft(self, text=TEXT, snapshot=None, canonical="e1"):
        from types import SimpleNamespace

        return SimpleNamespace(
            reply_text=text, draft_type="canonical_answer", citation_url=MID,
            snapshot=snapshot or self.snapshot(), last_checked=CHECKED, model_written=True,
            canonical_explainer_id=canonical,
        )  # fmt: skip

    def test_the_reviewer_accepts_the_explainers_links_and_date(self):
        assert Reviewer(None, REGISTRY).code_checks(self.review_draft()) == ()

    def test_the_reviewer_rejects_a_foreign_link_a_repeat_a_wrong_date_and_a_missing_link(self):
        r = Reviewer(None, REGISTRY)
        large = REGISTRY.get_scheme("hdfc-large-cap").source_url
        assert r.code_checks(self.review_draft(self.TEXT.replace(SMALL, large))) == (
            "bad_citation",
        )
        assert r.code_checks(self.review_draft(self.TEXT.replace(SMALL, MID))) == ("bad_citation",)
        assert r.code_checks(self.review_draft(self.TEXT.replace("20 Nov", "21 Nov"))) == (
            "bad_citation",
        )
        assert r.code_checks(
            self.review_draft("Only text.\n\nSource: (last checked 20 Nov 2026)")
        ) == ("bad_citation",)

    def test_without_the_canonical_id_two_links_are_still_a_bad_citation(self):
        r = Reviewer(None, REGISTRY)
        assert r.code_checks(self.review_draft(canonical=None)) == ("bad_citation",)

    async def test_an_edit_that_adds_a_third_link_cannot_pass(self):
        r = Reviewer(None, REGISTRY)
        large = REGISTRY.get_scheme("hdfc-large-cap").source_url
        assert r.code_checks(self.review_draft(self.TEXT + f" See {large}")) == ("bad_citation",)


# ── through the Controller ───────────────────────────────────────────────────


async def test_the_whole_flow_reaches_the_gate_with_the_explainer_recorded():
    class Lookup:
        async def find(self, q):
            return match()

    scan = OutScan(CLEAN, (CLEAN,))
    ctl = Controller(
        Stub(answered()), Stub(pat()), scan, canonical=Lookup(), composer=composer(),
        reviewer=Reviewer(None, REGISTRY), agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip
    outcome = await ctl.process(AcceptedQuestion("q1", "What is the exit load?", 0))
    assert outcome.status == "ready"
    step = outcome.steps[-1]
    assert step.draft.canonical_explainer_id == "e1" and step.review.status == "pass"
    assert scan.out_calls[0].citation_urls == (MID, SMALL)
