"""
controller.py — the Controller, dispatch half (plan task 3.6, arch §8.2, §8.4, §8.8; ADR-1).

    controller = Controller(facts_agent, pattern_agent, compliance_agent)
    aggregate = await controller.dispatch(accepted_question)        # never raises

Plain async Python, no orchestration framework (plan, "Decision: orchestration framework"). The model
never chooses the next step: the draft type comes from the fixed rule table below, a pure function of
three agent results. Composing, the outbound scan, review, rework and refinement are tasks 3.7 to 3.11 and
continue from the stage table at the bottom.

What dispatch does, in order:

1. **Canonical check** (arch §8.6). Looked up by ``CanonicalLookup`` (task 4.6: ``CanonicalStoreLookup``
   in ``canonical_lookup.py``); ``NoCanonical`` finds none, so the flow is "normal flow".
2. **Dispatch Facts, Pattern and Compliance-in in parallel**, each handed *only the redacted question*.
   Agents never call each other and never see each other's output (arch §8.2, edge-case 3.8); the Controller
   is the only place their results meet. Each call has its own timeout and the three together have an
   overall budget, so one hung agent cannot hold the question (edge-cases 3.4, 3.5, 3.10): a timeout, an
   exception or an unfinished agent becomes that agent's ``unavailable`` result, never a hang, and a
   timed-out agent is not retried in the same round.
3. **Aggregate** the three results.
4. **Decide the draft type** with the §8.4 table. Rules run in order and the first match decides:

   ==== ======================================== ==================== ==================================
   Rule When                                     Draft type           Notes
   ==== ======================================== ==================== ==================================
   1    Compliance-in flags ``pii``              (continue)           scrub the stored question, count
                                                                      ``pii_filter_miss``, then rules 2-8
   2    Compliance-in flags ``advice``           ``refusal``          a cited Facts sentence may be added
   3    Compliance-in flags ``returns``          ``performance_redirect``
   4a   Compliance-in ``unavailable``            ``needs_human``      never treated as clean
   4    Facts ``unavailable``                    ``needs_human``
   5    Facts ``ambiguous_scheme``               ``clarify``
   6    Facts ``not_covered``                    ``not_covered``
   6h   ...and the reason is ``hinglish``        ``needs_human``      open decision 2: a person answers
   7    Facts ``answered``; canonical covers it ``canonical_answer``      covers = Facts' page is one it cites
   8    Facts ``answered``                       ``answer``
   ==== ======================================== ==================== ==================================

   A compliance flag beats a fact (edge-case 3.7): "Should I switch funds given the exit load?" is refused
   even though Facts found the exit load. Advice beats returns when both are flagged.
5. **Priority and notes** for the routing note (written by the Composer, 3.7): Pattern ``rising`` is P1,
   ``recurring`` P2, ``one-off`` P3; ``insufficient_data``, ``not_applicable`` or ``unavailable`` is P3 and
   the reason is kept. ``needs_human`` is never below P2. A ``rising`` pattern next to a reply that
   closes the question is a **disagreement** (arch §8.3): the Controller flags it and the Composer words it.

Only counts, statuses and timings are logged; never the question, the reply or a flagged span.

Task 3.8 adds ``process()``: the whole flow from an accepted question to a draft that is ready for the human
approval gate (arch §6, §8.7). After ``dispatch`` it composes, scans the reply (Compliance-out), reviews it
(the ``Reviewer`` seam; the module is task 3.9) and, on a hard fail, reworks **once** per draft lineage; a second
hard fail is ``flagged`` (unsendable). Every step is recorded in a PII-free agent trace (persisted in task 3.14).
The Composer is injected as an object with ``compose`` and ``compose_template`` (this module cannot import it:
the Composer imports ``Aggregate`` from here).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal, Protocol

from src.core.config import settings
from src.core.hashing import input_hash
from src.core.logging import get_logger
from src.response_loop.compliance_agent import ComplianceAgent, ComplianceResult
from src.response_loop.facts_agent import HINGLISH, FactsAgent, FactsResult
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.pattern_agent import PatternAgent, PatternResult

log = get_logger(__name__)

DraftType = Literal[
    "refusal",
    "performance_redirect",
    "needs_human",
    "clarify",
    "not_covered",
    "canonical_answer",
    "answer",
]
Priority = Literal["P1", "P2", "P3"]
TIMEOUT = "timeout"
ERROR = "error"

#: Draft types whose reply closes the question; a ``rising`` pattern next to one is a disagreement (§8.3).
CLOSING_TYPES: frozenset[str] = frozenset(
    {"answer", "canonical_answer", "not_covered", "refusal", "performance_redirect"}
)
PRIORITY_BY_PATTERN: dict[str, Priority] = {"rising": "P1", "recurring": "P2", "one-off": "P3"}
_RANK = {"P1": 1, "P2": 2, "P3": 3}


# ── Canonical explainer seam (arch §8.6, filled in Phase 4) ───────────────────


@dataclass(frozen=True)
class CanonicalMatch:
    """The explainer a question matched, as it was at match time (task 4.6).

    The snapshot (wording, source links, last-checked date) travels with the match, so the Composer reuses
    exactly what the Controller matched even if the explainer is retired a moment later; approval then checks
    that it is still active (task 4.8, edge-case 4.6). The extra fields are optional so a bare id still works.
    """

    explainer_id: str
    fee_topic: str
    content: str = ""
    source_links: tuple[str, ...] = ()
    last_checked: date | None = None

    def covers(self, citation_url: str | None) -> bool:
        """Whether the explainer covers the page Facts answered from (task 4.7, edge-case 4.8).

        The weekly explainer cites two sample schemes, so a scheme-specific question usually names a page it
        does not cover; Facts' own citation then carries the answer and the explainer is not stretched to it.
        A match with no source links is a bare id (no snapshot) and is trusted, as before.
        """
        return not self.source_links or citation_url in self.source_links


class CanonicalLookup(Protocol):
    async def find(self, question: str) -> CanonicalMatch | None: ...


class NoCanonical:
    """Placeholder: no canonical explainer exists yet, so every question takes the normal flow."""

    async def find(self, question: str) -> CanonicalMatch | None:
        return None


# ── The decision table ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Decision:
    draft_type: DraftType
    rule: str  # "2", "4a", "8" ... the row of the §8.4 table that decided
    reason: str
    scrub_pii: bool = False  # rule 1 fired: the stored question must be scrubbed (task 3.18)
    #: Rule 2 only: Facts answered too, so one cited fact sentence may be added to the refusal.
    fact_sentence_allowed: bool = False


def decide(
    compliance: ComplianceResult,
    facts: FactsResult,
    canonical: CanonicalMatch | None = None,
) -> Decision:
    """The §8.4 rule table. Pure: the same three results always give the same draft type."""
    scrub = compliance.flagged and compliance.has("pii")  # rule 1, then continue

    if compliance.flagged and compliance.has("advice"):
        return Decision("refusal", "2", "compliance_in:advice", scrub, facts.usable)
    if compliance.flagged and compliance.has("returns"):
        return Decision("performance_redirect", "3", "compliance_in:returns", scrub)
    if compliance.status == "unavailable":  # never clean: a missed flag is the costly error
        return Decision(
            "needs_human", "4a", f"compliance_in_unavailable:{compliance.reason}", scrub
        )
    if facts.status == "unavailable":
        return Decision("needs_human", "4", f"facts_unavailable:{facts.reason}", scrub)
    if facts.status == "ambiguous_scheme":
        return Decision("clarify", "5", "facts:ambiguous_scheme", scrub)
    if facts.status == "not_covered" and facts.reason == HINGLISH:
        # Open decision 2 (default): a Hinglish question is `not_covered`, then `needs_human`. Retrieval of
        # Hinglish is unreliable, so a person answers rather than the loop sending an English refusal.
        return Decision("needs_human", "6h", "facts:hinglish", scrub)
    if facts.status == "not_covered":
        return Decision("not_covered", "6", f"facts:not_covered:{facts.reason}", scrub)
    if facts.usable and canonical is not None and canonical.covers(facts.citation_url):
        return Decision("canonical_answer", "7", f"canonical:{canonical.explainer_id}", scrub)
    if facts.usable:
        return Decision("answer", "8", "facts:answered", scrub)
    # An 'answered' result that is not usable (no citation) cannot be stated as a fact.
    return Decision("not_covered", "6", "facts:answer_not_usable", scrub)


def priority_for(pattern: PatternResult, draft_type: DraftType) -> tuple[Priority, str]:
    """(priority, why) from Pattern (arch §8.4). ``needs_human`` is never below P2."""
    mapped = PRIORITY_BY_PATTERN.get(pattern.classification)
    if mapped is None:  # insufficient_data, not_applicable, unavailable
        priority: Priority = "P3"
        why = f"pattern {pattern.classification}" + (
            f" ({pattern.reason})" if pattern.reason else ""
        )
    else:
        priority, why = mapped, f"pattern {pattern.classification}"
    if draft_type == "needs_human" and _RANK[priority] > _RANK["P2"]:
        return "P2", f"{why}; raised to P2 because a person must answer"
    return priority, why


# ── Aggregate ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Aggregate:
    """Everything the Composer and the later stages receive: the three results and the decision."""

    question_id: str
    question: str = field(repr=False)  # the redacted question; never logged or printed
    facts: FactsResult
    pattern: PatternResult
    compliance: ComplianceResult
    canonical: CanonicalMatch | None
    decision: Decision
    priority: Priority
    priority_reason: str
    notes: tuple[str, ...]
    disagreement: bool  # Pattern is rising next to a reply that closes the question (arch §8.3)
    pii_filter_misses: int  # residual spans Compliance-in found (a count; never what they were)
    tokens_used: int
    elapsed_ms: int
    agent_ms: dict[str, int] = field(default_factory=dict)

    @property
    def draft_type(self) -> DraftType:
        return self.decision.draft_type

    @property
    def next_stage(self) -> str:
        return next_stage(self.decision.draft_type)

    def summary(self) -> dict[str, Any]:
        """A PII-free dict for the trace (task 3.14) and the routing note."""
        return {
            "question_id": self.question_id,
            "draft_type": self.decision.draft_type,
            "rule": self.decision.rule,
            "reason": self.decision.reason,
            "facts": self.facts.status,
            "pattern": self.pattern.classification,
            "compliance": self.compliance.status,
            "compliance_flags": list(self.compliance.flags),
            "priority": self.priority,
            "priority_reason": self.priority_reason,
            "notes": list(self.notes),
            "disagreement": self.disagreement,
            "pii_filter_misses": self.pii_filter_misses,
            "tokens": self.tokens_used,
            "elapsed_ms": self.elapsed_ms,
            "agent_ms": dict(self.agent_ms),
        }


# ── Stage table (the one place that says what may follow what) ────────────────

#: Stages the Controller moves through (arch §6). ``rework`` runs at most once per draft lineage (edge-case 3.15);
#: ``refine`` (task 3.11) re-enters at ``compose`` and is capped at 5 rounds.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "intake": ("dispatch",),
    "dispatch": ("aggregate",),
    "aggregate": ("compose", "needs_human"),
    "compose": ("compliance_out", "needs_human"),
    "compliance_out": ("review", "rework", "flagged"),
    "review": ("ready", "rework", "flagged"),
    "rework": ("compliance_out",),
    "ready": (),  # terminal: waits at the human approval gate (task 3.15)
    "flagged": (),  # terminal: failed twice; unsendable, shown in the queue with its status
    "needs_human": (),  # terminal: no customer-facing text; the question goes to the human queue
}
START = "intake"
MAX_REWORKS = 1  # per draft lineage, whichever component fails second (arch §6, edge-case 3.15)
MAX_REFINEMENTS = 5  # per question; the 6th request is refused (edge-case 3.17)


def next_stage(draft_type: str) -> str:
    """After ``aggregate``: a person answers ``needs_human``; every other draft type is composed."""
    return "needs_human" if draft_type == "needs_human" else "compose"


def reachable(start: str = START) -> set[str]:
    seen, todo = set(), [start]
    while todo:
        stage = todo.pop()
        if stage in seen:
            continue
        seen.add(stage)
        todo += TRANSITIONS[stage]
    return seen


def render_mermaid() -> str:
    """The stage table as a Mermaid flowchart, for the docs and the demo (rendered from the table itself)."""
    lines = ["flowchart TD"]
    lines += [f"    {a} --> {b}" for a, targets in TRANSITIONS.items() for b in targets]
    return "\n".join(lines)


# ── Post-compose types (task 3.8) ─────────────────────────────────────────────

#: Compliance-out flag → the Reviewer's failure type (arch §8.7).
FAILURE_FOR_FLAG: dict[str, str] = {
    "advice": "advice_language",
    "returns": "return_figure",
    "pii": "pii",
    "uncited": "uncited_claim",
    "bad_citation": "bad_citation",
}
#: Failure type → what the single rework does (arch §8.7). The Reviewer (3.9) adds ``over_cap``; 3.10 refines.
REWORK_ACTION: dict[str, str] = {
    "uncited_claim": "rerun_facts_then_compose",
    "advice_language": "recompose",
    "return_figure": "recompose",
    "pii": "scrub_then_recompose",
    "over_cap": "recompose_shorter",
    "bad_citation": "recompose_facts_urls_only",
}
OutcomeStatus = Literal["ready", "flagged", "needs_human"]


@dataclass(frozen=True)
class ReviewResult:
    """The Reviewer's verdict (task 3.9). ``unavailable`` leaves code checks only and still needs a human."""

    status: Literal["pass", "fail", "unavailable"]
    failures: tuple[str, ...] = ()  # failure types, e.g. ``uncited_claim``
    reason: str | None = None
    tokens_used: int = 0


class Reviewer(Protocol):
    async def review(self, question: str, draft: Any, facts: FactsResult) -> ReviewResult: ...


class NoReviewer:
    """Placeholder until task 3.9: the draft goes on with code checks only, flagged ``reviewer_unavailable``."""

    async def review(self, question: str, draft: Any, facts: FactsResult) -> ReviewResult:
        return ReviewResult("unavailable", reason="reviewer_not_built")


class Composing(Protocol):
    async def compose(self, aggregate: Aggregate, *, shorter: bool = False) -> Any: ...

    def compose_template(
        self, aggregate: Aggregate, *, shorter: bool = False, log_it: bool = True
    ) -> Any: ...


@dataclass(frozen=True)
class TraceEntry:
    """One agent call, PII-free (arch §13, task 3.14 persists it): a keyed hash of the input, never the text."""

    agent: str
    input_hash: str
    status: Literal["ok", "timeout", "error", "unavailable"]
    round: int  # 0 first pass, 1 the rework
    latency_ms: int
    prompt_version: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class DraftStep:
    """One draft version the flow made and what the checks said about it (saved as a ``Draft`` row, ADR-10)."""

    draft: Any  # ComposedDraft
    origin: Literal["composed", "rework"]
    outbound: ComplianceResult | None
    review: ReviewResult | None
    failures: tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    """The end of the flow for one question: a draft waiting at the approval gate, flagged, or for a person."""

    status: OutcomeStatus
    aggregate: Aggregate
    draft: Any  # ComposedDraft
    outbound: ComplianceResult | None
    review: ReviewResult | None
    rework_count: int
    failures: tuple[
        str, ...
    ]  # failure types that ended or triggered the flow ([] when it passed first time)
    incomplete_checks: tuple[
        str, ...
    ]  # e.g. ``reviewer_unavailable``: still needs a human approval
    trace: tuple[TraceEntry, ...]
    steps: tuple[
        DraftStep, ...
    ]  # every version in order: the first composed draft, then the rework
    tokens_used: int
    elapsed_ms: int

    @property
    def sendable(self) -> bool:
        """May reach the approval gate. A flagged draft cannot; it is shown in the queue with its status."""
        return self.status == "ready"

    def summary(self) -> dict[str, Any]:
        return {
            "question_id": self.aggregate.question_id,
            "status": self.status,
            "draft_type": self.aggregate.draft_type,
            "rework_count": self.rework_count,
            "failures": list(self.failures),
            "incomplete_checks": list(self.incomplete_checks),
            "tokens": self.tokens_used,
            "elapsed_ms": self.elapsed_ms,
            "trace": [e.agent + ":" + e.status for e in self.trace],
        }


def refinement_allowed(round_number: int) -> bool:
    """Refinement round numbers start at 1; the 6th is refused (edge-case 3.17). Used by task 3.11."""
    return 1 <= round_number <= MAX_REFINEMENTS


def failures_of(outbound: ComplianceResult | None, review: ReviewResult | None) -> tuple[str, ...]:
    """Hard-fail types from the outbound scan and the Reviewer, in that order, without repeats."""
    found: list[str] = []
    if outbound is not None and outbound.flagged:
        found += [FAILURE_FOR_FLAG.get(f, f) for f in outbound.flags]
    if review is not None and review.status == "fail":
        found += list(review.failures) or ["review_failed"]
    return tuple(dict.fromkeys(found))


def _trace_status(result: Any) -> Literal["ok", "timeout", "error", "unavailable"]:
    status = getattr(result, "status", None) or getattr(result, "classification", None)
    if status != "unavailable":
        return "ok"
    reason = str(getattr(result, "reason", "") or "")
    if reason.startswith(TIMEOUT):
        return "timeout"
    if reason.startswith(ERROR):
        return "error"
    return "unavailable"


# ── Dispatch ──────────────────────────────────────────────────────────────────


class Controller:
    def __init__(
        self,
        facts: FactsAgent,
        pattern: PatternAgent,
        compliance: ComplianceAgent,
        *,
        canonical: CanonicalLookup | None = None,
        composer: Composing | None = None,
        reviewer: Reviewer | None = None,
        agent_timeout_seconds: float | None = None,
        dispatch_budget_seconds: float | None = None,
    ) -> None:
        self._facts = facts
        self._pattern = pattern
        self._compliance = compliance
        self._canonical = canonical or NoCanonical()
        self._composer = composer
        self._reviewer = reviewer or NoReviewer()
        self._agent_timeout = agent_timeout_seconds or settings.controller_agent_timeout_seconds
        self._budget = dispatch_budget_seconds or settings.controller_dispatch_budget_seconds

    async def dispatch(self, question: AcceptedQuestion) -> Aggregate:
        """Run the three agents in parallel and decide the draft type. Never raises (cancellation excepted)."""
        started = time.monotonic()
        text = question.text

        canonical = await self._find_canonical(text)

        calls: dict[str, tuple[Callable[[], Awaitable[Any]], Callable[[str], Any]]] = {
            "facts": (lambda: self._facts.run(text), _facts_unavailable),
            "pattern": (lambda: self._pattern.run(text), _pattern_unavailable),
            "compliance": (lambda: self._compliance.scan_inbound(text), _compliance_unavailable),
        }
        results, agent_ms = await self._run_parallel(calls)
        facts: FactsResult = results["facts"]
        pattern: PatternResult = results["pattern"]
        compliance: ComplianceResult = results["compliance"]

        decision = decide(compliance, facts, canonical)
        priority, why = priority_for(pattern, decision.draft_type)
        disagreement = pattern.classification == "rising" and decision.draft_type in CLOSING_TYPES
        misses = compliance.pii_spans if decision.scrub_pii else 0
        notes = self._notes(decision, pattern, compliance, facts, misses, canonical)
        aggregate = Aggregate(
            question_id=question.question_id,
            question=text,
            facts=facts,
            pattern=pattern,
            compliance=compliance,
            canonical=canonical,
            decision=decision,
            priority=priority,
            priority_reason=why,
            notes=notes,
            disagreement=disagreement,
            pii_filter_misses=misses,
            tokens_used=facts.tokens_used + pattern.tokens_used + compliance.tokens_used,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            agent_ms=agent_ms,
        )
        log.info("controller_dispatch", category="response_loop", **aggregate.summary())
        return aggregate

    async def process(self, question: AcceptedQuestion) -> Outcome:
        """The whole flow for one question (arch §6): dispatch, compose, Compliance-out, Reviewer, one rework.

        Never raises (cancellation excepted). A hard fail (an outbound flag or a Reviewer failure) reworks the
        draft once; a second hard fail is ``flagged`` and unsendable, whichever component fails second. An
        unavailable Compliance-out or Reviewer is not a hard fail (a rework cannot fix a budget) and is never
        ``clean``: the draft goes on with ``incomplete_checks`` and still needs a human approval.
        """
        if self._composer is None:
            raise RuntimeError("Controller.process needs a composer")
        started = time.monotonic()
        text = question.text
        key = input_hash(text)
        trace: list[TraceEntry] = []
        aggregate = await self.dispatch(question)
        for name, result, version in (
            ("facts", aggregate.facts, None),
            ("pattern", aggregate.pattern, None),
            ("compliance_in", aggregate.compliance, "compliance_in.v1"),
        ):
            trace.append(
                TraceEntry(
                    name,
                    key,
                    _trace_status(result),
                    0,
                    aggregate.agent_ms.get(name.split("_")[0], 0),
                    version,
                    getattr(result, "reason", None),
                )  # fmt: skip
            )
        tokens = aggregate.tokens_used
        rework_count = 0
        failures: tuple[str, ...] = ()
        draft = await self._compose(aggregate, trace, key, 0, shorter=False, rework=False)
        tokens += draft.tokens_used
        steps: list[DraftStep] = []
        if aggregate.draft_type == "needs_human":
            steps.append(DraftStep(draft, "composed", None, None, ()))
            return self._finish(
                "needs_human",
                aggregate,
                draft,
                None,
                None,
                0,
                (),
                (),
                trace,
                tokens,
                started,
                steps,
            )

        while True:
            outbound = await self._scan_out(draft, trace, key, rework_count)
            tokens += outbound.tokens_used
            review = None
            if (
                not outbound.flagged
            ):  # a code or model flag is already a hard fail: no Reviewer call is spent
                review = await self._review(aggregate, draft, trace, key, rework_count)
                tokens += review.tokens_used
            failures = failures_of(outbound, review)
            steps.append(
                DraftStep(
                    draft, "rework" if rework_count else "composed", outbound, review, failures
                )
            )
            if not failures:
                incomplete = tuple(
                    n for n, bad in (
                        ("compliance_out_unavailable", outbound.status == "unavailable"),
                        ("reviewer_unavailable", review is not None and review.status == "unavailable"),
                    ) if bad
                )  # fmt: skip
                return self._finish(
                    "ready",
                    aggregate,
                    draft,
                    outbound,
                    review,
                    rework_count,
                    (),
                    incomplete,
                    trace,
                    tokens,
                    started,
                    steps,
                )
            if (
                rework_count >= MAX_REWORKS
            ):  # the second hard fail: flagged, unsendable (edge-case 3.15)
                return self._finish(
                    "flagged",
                    aggregate,
                    draft,
                    outbound,
                    review,
                    rework_count,
                    failures,
                    (),
                    trace,
                    tokens,
                    started,
                    steps,
                )
            rework_count += 1
            aggregate, draft, spent = await self._rework(
                aggregate, failures, trace, key, rework_count
            )
            tokens += spent
            if aggregate.draft_type == "needs_human":  # re-running Facts left nothing to say
                steps.append(DraftStep(draft, "rework", None, None, ()))
                return self._finish(
                    "needs_human",
                    aggregate,
                    draft,
                    outbound,
                    review,
                    rework_count,
                    failures,
                    (),
                    trace,
                    tokens,
                    started,
                    steps,
                )

    # ── Internals ──────────────────────────────────────────────────────────────

    async def _compose(
        self,
        aggregate: Aggregate,
        trace: list[TraceEntry],
        key: str,
        round_: int,
        *,
        shorter: bool,
        rework: bool,
    ) -> Any:
        assert self._composer is not None
        t0 = time.monotonic()
        try:
            if (
                rework
            ):  # the deterministic draft: re-asking the model with the same facts changes nothing
                draft = self._composer.compose_template(aggregate, shorter=shorter)
            else:
                draft = await self._composer.compose(aggregate, shorter=shorter)
            status, detail = "ok", getattr(draft, "fallback_reason", None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the Composer never raises, but the Controller does not rely on it
            log.warning("composer_raised", category="response_loop", error=type(exc).__name__)
            draft = self._composer.compose_template(aggregate, shorter=shorter, log_it=False)
            status, detail = "error", type(exc).__name__
        trace.append(
            TraceEntry(
                "composer", key, status, round_, int((time.monotonic() - t0) * 1000),  # type: ignore[arg-type]
                "composer.v1" if getattr(draft, "composer_source", "template") == "model" else None, detail,
            )
        )  # fmt: skip
        return draft

    async def _scan_out(
        self, draft: Any, trace: list[TraceEntry], key: str, round_: int
    ) -> ComplianceResult:
        t0 = time.monotonic()
        try:
            result = await asyncio.wait_for(
                self._compliance.scan_outbound(draft.outbound()), self._agent_timeout
            )
        except TimeoutError:
            result = ComplianceResult("unavailable", reason=TIMEOUT, mode="outbound")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "agent_raised",
                category="response_loop",
                agent="compliance_out",
                error=type(exc).__name__,
            )
            result = ComplianceResult(
                "unavailable", reason=f"{ERROR}:{type(exc).__name__}", mode="outbound"
            )
        trace.append(
            TraceEntry(
                "compliance_out", key, _trace_status(result), round_, int((time.monotonic() - t0) * 1000),
                "compliance_out.v1", ",".join(result.flags) or result.reason,
            )
        )  # fmt: skip
        return result

    async def _review(
        self, aggregate: Aggregate, draft: Any, trace: list[TraceEntry], key: str, round_: int
    ) -> ReviewResult:
        t0 = time.monotonic()
        try:
            result = await asyncio.wait_for(
                self._reviewer.review(aggregate.question, draft, aggregate.facts),
                self._agent_timeout,
            )
        except TimeoutError:
            result = ReviewResult("unavailable", reason=TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "agent_raised", category="response_loop", agent="reviewer", error=type(exc).__name__
            )
            result = ReviewResult("unavailable", reason=f"{ERROR}:{type(exc).__name__}")
        trace.append(
            TraceEntry(
                "reviewer", key, _trace_status(result), round_, int((time.monotonic() - t0) * 1000),
                None, ",".join(result.failures) or result.reason,
            )
        )  # fmt: skip
        return result

    async def _rework(
        self,
        aggregate: Aggregate,
        failures: tuple[str, ...],
        trace: list[TraceEntry],
        key: str,
        round_: int,
    ) -> tuple[Aggregate, Any, int]:
        """The one rework (arch §8.7): the first failure's action. Returns the aggregate, new draft and tokens."""
        action = REWORK_ACTION.get(failures[0], "recompose")
        spent = 0
        if action == "rerun_facts_then_compose":
            t0 = time.monotonic()
            facts, _ = await self._guarded(
                "facts", lambda: self._facts.run(aggregate.question), _facts_unavailable
            )
            decision = decide(aggregate.compliance, facts, aggregate.canonical)
            priority, why = priority_for(aggregate.pattern, decision.draft_type)
            aggregate = replace(
                aggregate, facts=facts, decision=decision, priority=priority, priority_reason=why
            )
            spent += facts.tokens_used
            trace.append(
                TraceEntry(
                    "facts",
                    key,
                    _trace_status(facts),
                    round_,
                    int((time.monotonic() - t0) * 1000),
                    None,
                    "rework",
                )
            )
        draft = await self._compose(
            aggregate, trace, key, round_, shorter=action == "recompose_shorter", rework=True
        )
        return aggregate, draft, spent

    def _finish(
        self, status: OutcomeStatus, aggregate: Aggregate, draft: Any, outbound: ComplianceResult | None,
        review: ReviewResult | None, rework_count: int, failures: tuple[str, ...], incomplete: tuple[str, ...],
        trace: list[TraceEntry], tokens: int, started: float, steps: list[DraftStep],
    ) -> Outcome:  # fmt: skip
        outcome = Outcome(
            status, aggregate, draft, outbound, review, rework_count, failures, incomplete,
            tuple(trace), tuple(steps), tokens, int((time.monotonic() - started) * 1000),
        )  # fmt: skip
        log.info("controller_process", category="response_loop", **outcome.summary())
        return outcome

    async def _find_canonical(self, text: str) -> CanonicalMatch | None:
        try:
            return await self._canonical.find(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a lookup failure means the normal flow, not a failed question
            log.warning(
                "canonical_lookup_error", category="response_loop", error=type(exc).__name__
            )
            return None

    async def _guarded(
        self, name: str, make: Callable[[], Awaitable[Any]], fallback: Callable[[str], Any]
    ) -> tuple[Any, int]:
        """One agent call under its own timeout. A timeout or an exception is that agent's unavailable result."""
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(make(), self._agent_timeout)
        except TimeoutError:
            result = fallback(TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - agents do not raise, but the Controller does not rely on it
            log.warning(
                "agent_raised", category="response_loop", agent=name, error=type(exc).__name__
            )
            result = fallback(f"{ERROR}:{type(exc).__name__}")
        return result, int((time.monotonic() - started) * 1000)

    async def _run_parallel(
        self, calls: dict[str, tuple[Callable[[], Awaitable[Any]], Callable[[str], Any]]]
    ) -> tuple[dict[str, Any], dict[str, int]]:
        """All calls at once; the overall budget bounds the wait. An unfinished agent is ``unavailable``."""
        tasks = {
            name: asyncio.create_task(self._guarded(name, make, fallback), name=f"agent:{name}")
            for name, (make, fallback) in calls.items()
        }
        try:
            await asyncio.wait(tasks.values(), timeout=self._budget)
        except asyncio.CancelledError:
            for task in tasks.values():
                task.cancel()
            raise
        results: dict[str, Any] = {}
        agent_ms: dict[str, int] = {}
        for name, task in tasks.items():
            if task.done() and not task.cancelled() and task.exception() is None:
                results[name], agent_ms[name] = task.result()
            else:  # over the overall budget: stop it and call it unavailable (edge-case 3.10)
                task.cancel()
                results[name] = calls[name][1](TIMEOUT)
                agent_ms[name] = int(self._budget * 1000)
        return results, agent_ms

    @staticmethod
    def _notes(
        decision: Decision,
        pattern: PatternResult,
        compliance: ComplianceResult,
        facts: FactsResult,
        misses: int,
        canonical: CanonicalMatch | None = None,
    ) -> tuple[str, ...]:
        notes: list[str] = []
        if canonical is not None and decision.draft_type == "answer":
            # A topic match whose explainer does not cover the page Facts answered from: Facts carries the answer.
            notes.append(f"canonical_not_covering:{canonical.fee_topic}")
        if decision.scrub_pii:
            notes.append(f"pii_filter_miss:{misses}")  # a count; the scrub itself is task 3.18
        if pattern.classification == "unavailable":
            notes.append(f"pattern_unavailable:{pattern.reason}")
        elif pattern.classification == "insufficient_data":
            notes.append(f"pattern_insufficient_data:{pattern.reason}")
        if decision.draft_type == "refusal" and decision.fact_sentence_allowed:
            notes.append("fact_available_for_refusal")
        if facts.status == "answered" and facts.source == "extractive":
            notes.append(f"facts_extractive:{facts.fallback_reason}")
        if compliance.status == "flagged" and len(compliance.flags) > 1:
            notes.append("multiple_compliance_flags:" + ",".join(compliance.flags))
        return tuple(notes)


def _facts_unavailable(reason: str) -> FactsResult:
    return FactsResult("unavailable", reason=reason)


def _pattern_unavailable(reason: str) -> PatternResult:
    return PatternResult("unavailable", reason=reason)


def _compliance_unavailable(reason: str) -> ComplianceResult:
    return ComplianceResult("unavailable", reason=reason, mode="inbound")
