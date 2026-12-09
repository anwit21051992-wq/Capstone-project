"""
facts_agent.py — the Facts Agent of the response loop (plan task 3.2, arch §8C).

    result = await FactsAgent(generator).run(redacted_question)      # never raises

Input is the **redacted** question from intake (3.1). Output is one ``FactsResult``:

    answered         answer + exactly one citation + a snapshot to store with the draft
    not_covered      the corpus does not hold it (+ the search terms used, and why)
    ambiguous_scheme the question needs a scheme or product it does not name (+ the candidates)
    unavailable      the agent could not decide: timeout, model or retrieval failure

What this agent is, and is not:

* **It never answers from model knowledge.** Retrieval above the calibrated threshold (task 1.14) is
  required before any model call, and the model sees only the retrieved chunks (task 1.8). Below the
  threshold the result is ``not_covered``.
* **It does not refuse advice.** Three advice questions were answered in Phase 1 (``g171``, ``g084``,
  ``g173``): a fact exists for them, and Facts is not the component that decides they must not be
  answered. Refusing them is the inbound Compliance Agent's job (3.4) and the Controller's rule that
  a compliance flag beats a fact (arch §8.4); tests send them through the Controller.
* **Hinglish is ``not_covered``** (open decision 2, default). Retrieval of Hinglish is unreliable (4 of
  the 12 Phase 1 retrieval misses; one pricing question was answered from the wrong chunk), so a
  question with two or more Hinglish markers is not sent to retrieval or the model at all; the
  Controller turns ``not_covered`` into ``needs_human``. A human answers it; no wrong fact is given.
* **A timeout is ``unavailable``, not a hang** (edge-cases 3.4, 3.10). The whole call, retrieval
  included, is bounded by the per-agent timeout (arch §8.8, 20 s). The Controller does not retry it in
  the same round.
* **A rate-limited model degrades, it does not fail.** When the token budget blocks the call the answer
  is the chunk's own text with the same citation (``source = extractive``, task 1.8).
* **Isolated.** It imports the corpus (``src.core``) and nothing from another agent (task 3.12).
* **PII-free logs.** One line per call: status, reason, source, counts and timing; never the question.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

from src.core.answer_generator import FactsAnswer, FactsAnswerGenerator
from src.core.config import settings
from src.core.logging import get_logger

log = get_logger(__name__)

Status = Literal["answered", "not_covered", "ambiguous_scheme", "unavailable"]

#: ``reason`` values this agent adds to the retriever's own (``below_threshold``, ``topic_unplaced`` ...).
HINGLISH = "hinglish"
TIMEOUT = "timeout"
ERROR = "error"

_HINGLISH = re.compile(
    r"\b(hai|hain|nahi|nhi|kya|kar|karo|karu|karna|ka|ke|ki|mein|mai|kaise|kab|kaun|kitna|kitni|kitne"
    r"|lagta|lagti|leta|deta|dikhata|saal|mujhe|bahut|paisa|hoga|chahiye|batao)\b",
    re.IGNORECASE,
)
MIN_HINGLISH_MARKERS = 2  # one short word ("ka", "kar") can be an English fragment


def looks_hinglish(text: str) -> bool:
    return len(_HINGLISH.findall(text)) >= MIN_HINGLISH_MARKERS


@dataclass(frozen=True)
class FactsResult:
    status: Status
    answer: str | None = None
    citation_url: str | None = None
    last_checked: str | None = None  # ISO date, the oldest chunk used
    snapshot: dict[str, Any] | None = None  # source_url, last_checked, chunk ids + content hashes
    reason: str | None = None  # why not_covered or unavailable
    source: Literal["llm", "cache", "extractive"] | None = None
    fallback_reason: str | None = None  # why source == "extractive"
    search_terms: tuple[str, ...] = ()
    candidate_scheme_ids: tuple[str, ...] = ()
    #: Schemes and products the question named (the Composer links one factsheet from it, arch §8.4 rule 3).
    scheme_ids: tuple[str, ...] = ()
    unsupported_terms: tuple[str, ...] = ()
    tokens_used: int = 0
    elapsed_ms: int = 0

    @property
    def usable(self) -> bool:
        """True when the Composer may state this as a fact."""
        return self.status == "answered" and bool(self.answer) and self.citation_url is not None

    def render(self) -> str:
        """The answer and its one citation (only for ``answered``)."""
        if not self.usable:
            raise ValueError(f"nothing to render for status {self.status!r}")
        return f"{self.answer}\n\nSource: {self.citation_url} (last checked {self.last_checked})"


def _from_answer(answer: FactsAnswer, elapsed_ms: int) -> FactsResult:
    named = tuple(answer.retrieval.scheme_ids) if answer.retrieval is not None else ()
    if answer.status == "answered":
        citation = answer.citation
        if citation is None or not answer.answer:  # an answer without a citation is not an answer
            return FactsResult("not_covered", reason="no_citation", elapsed_ms=elapsed_ms)
        return FactsResult(
            "answered",
            answer=answer.answer,
            citation_url=citation.source_url,
            last_checked=citation.snapshot()["last_checked"],
            snapshot=citation.snapshot(),
            source=answer.source,
            fallback_reason=answer.fallback_reason,
            search_terms=answer.search_terms,
            scheme_ids=named,
            unsupported_terms=answer.unsupported_terms,
            tokens_used=answer.tokens_used,
            elapsed_ms=elapsed_ms,
        )
    return FactsResult(
        answer.status,
        reason=answer.reason,
        search_terms=answer.search_terms,
        candidate_scheme_ids=answer.candidate_scheme_ids,
        scheme_ids=named,
        unsupported_terms=answer.unsupported_terms,
        tokens_used=answer.tokens_used,
        elapsed_ms=elapsed_ms,
    )


class FactsAgent:
    def __init__(
        self,
        generator: FactsAnswerGenerator,
        *,
        timeout_seconds: float | None = None,
    ) -> None:
        self._generator = generator
        self._timeout = timeout_seconds or settings.facts_timeout_seconds

    async def run(self, question: str) -> FactsResult:
        """Answer the redacted *question* from the corpus. Never raises (cancellation excepted)."""
        started = time.monotonic()

        def ms() -> int:
            return int((time.monotonic() - started) * 1000)

        if not question or not question.strip():  # intake rejects these; defence in depth
            return self._done(FactsResult("not_covered", reason="empty_question"), ms())
        if looks_hinglish(question):
            return self._done(FactsResult("not_covered", reason=HINGLISH), ms())

        try:
            answer = await asyncio.wait_for(self._generator.answer(question), self._timeout)
        except TimeoutError:
            return self._done(FactsResult("unavailable", reason=TIMEOUT), ms())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - model, vector store and embedder all raise their own types
            log.warning("facts_agent_error", category="facts", error=type(exc).__name__)
            return self._done(
                FactsResult("unavailable", reason=f"{ERROR}:{type(exc).__name__}"), ms()
            )
        return self._done(_from_answer(answer, ms()), ms())

    @staticmethod
    def _done(result: FactsResult, elapsed_ms: int) -> FactsResult:
        result = FactsResult(**{**result.__dict__, "elapsed_ms": elapsed_ms})
        log.info(
            "facts_agent",
            category="response_loop",
            agent="facts",
            status=result.status,
            reason=result.reason,
            source=result.source,
            fallback_reason=result.fallback_reason,
            tokens=result.tokens_used,
            elapsed_ms=elapsed_ms,
        )  # the question text is deliberately not logged
        return result
