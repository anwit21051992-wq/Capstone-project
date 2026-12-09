"""
controller.py — the Controller, dispatch half (plan task 3.6, arch §8.2, §8.4, §8.8; ADR-1).

    controller = Controller(facts_agent, pattern_agent, compliance_agent)
    aggregate = await controller.dispatch(accepted_question)        # never raises

Plain async Python, no orchestration framework (plan, "Decision: orchestration framework"). The model
never chooses the next step: the draft type comes from the fixed rule table below, a pure function of
three agent results. Composing, the outbound scan, review, rework and refinement are tasks 3.7 to 3.11 and
continue from the stage table at the bottom.

What dispatch does, in order:

1. **Canonical check** (arch §8.6). A placeholder until Phase 4 has active canonical explainers: it finds
   none, so the flow is "normal flow". The seam is ``CanonicalLookup``.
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
   7    Facts ``answered`` and a canonical match ``canonical_answer``
   8    Facts ``answered``                       ``answer``
   ==== ======================================== ==================== ==================================

   A compliance flag beats a fact (edge-case 3.7): "Should I switch funds given the exit load?" is refused
   even though Facts found the exit load. Advice beats returns when both are flagged.
5. **Priority and notes** for the routing note (written by the Composer, 3.7): Pattern ``rising`` is P1,
   ``recurring`` P2, ``one-off`` P3; ``insufficient_data``, ``not_applicable`` or ``unavailable`` is P3 and
   the reason is kept. ``needs_human`` is never below P2. A ``rising`` pattern next to a reply that
   closes the question is a **disagreement** (arch §8.3): the Controller flags it and the Composer words it.

Only counts, statuses and timings are logged; never the question, the reply or a flagged span.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from src.core.config import settings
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
    explainer_id: str
    fee_topic: str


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
    if facts.usable and canonical is not None:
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

#: Stages the Controller moves through. Tasks 3.8, 3.10 and 3.11 add the stages after ``compose``.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "intake": ("dispatch",),
    "dispatch": ("aggregate",),
    "aggregate": ("compose", "needs_human"),
    "compose": (),  # task 3.7 / 3.8 continue from here
    "needs_human": (),  # terminal: no customer-facing text; the question goes to the human queue
}
START = "intake"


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


# ── Dispatch ──────────────────────────────────────────────────────────────────


class Controller:
    def __init__(
        self,
        facts: FactsAgent,
        pattern: PatternAgent,
        compliance: ComplianceAgent,
        *,
        canonical: CanonicalLookup | None = None,
        agent_timeout_seconds: float | None = None,
        dispatch_budget_seconds: float | None = None,
    ) -> None:
        self._facts = facts
        self._pattern = pattern
        self._compliance = compliance
        self._canonical = canonical or NoCanonical()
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
        notes = self._notes(decision, pattern, compliance, facts, misses)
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

    # ── Internals ──────────────────────────────────────────────────────────────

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
    ) -> tuple[str, ...]:
        notes: list[str] = []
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
