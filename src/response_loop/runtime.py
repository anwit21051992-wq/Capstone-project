"""
runtime.py — runs one accepted question through the Controller and saves the result (plan task 3.16).

    processor = QuestionProcessor(controller, session_factory)
    await processor.run(accepted_question)          # never raises

``POST /api/questions`` returns at once and this runs in the background ("processing is asynchronous",
arch §10.4). The question is claimed first (``pending`` -> ``processing``), so a repeated call does nothing;
if anything fails after that the question goes to a person (``needs_human``) with no draft rather than being
left ``processing`` or lost. Only ids, statuses and counts are logged. The real stack is built by
``build_default_processor`` (needs the embedding model, so it is only called when the app first needs it).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.logging import get_logger
from src.response_loop.controller import Controller
from src.response_loop.intake import AcceptedQuestion
from src.response_loop.store import claim_for_processing, save_outcome, set_status

log = get_logger(__name__)


class QuestionProcessor:
    def __init__(
        self,
        controller: Controller,
        session_factory: Callable[[], Any] | async_sessionmaker[AsyncSession],
    ) -> None:
        self._controller = controller
        self._sessions = session_factory

    async def run(self, question: AcceptedQuestion) -> None:
        """Claim, process, save. Never raises (cancellation excepted)."""
        try:
            async with self._sessions() as session:
                if not await claim_for_processing(session, question.question_id):
                    log.info(
                        "question_not_claimed",
                        category="response_loop",
                        question_id=question.question_id,
                    )
                    return
                outcome = await self._controller.process(question)
                await save_outcome(session, outcome)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed run must end with a person, not a stuck question
            log.error(
                "question_processing_failed",
                category="response_loop",
                question_id=question.question_id,
                error=type(exc).__name__,
            )
            await self._hand_to_a_person(question.question_id)

    async def _hand_to_a_person(self, question_id: str) -> None:
        try:
            async with self._sessions() as session:
                await session.rollback()
                await set_status(session, question_id, "needs_human")
        except Exception as exc:  # noqa: BLE001 - nothing more can be done; crash recovery (3.19) finds it
            log.error("question_handoff_failed", category="response_loop", error=type(exc).__name__)


def build_default_processor(session_factory: Callable[[], Any]) -> QuestionProcessor:
    """The real stack: BGE retriever, the five agents, the Composer and the Reviewer."""
    from src.core.answer_generator import FactsAnswerGenerator
    from src.core.embedder import get_embedder
    from src.core.registry import SourceRegistry
    from src.core.retriever import Retriever
    from src.core.vector_store import VectorStore
    from src.response_loop.canonical_lookup import CanonicalStoreLookup
    from src.response_loop.compliance_agent import ComplianceAgent
    from src.response_loop.composer import Composer
    from src.response_loop.facts_agent import FactsAgent
    from src.response_loop.pattern_agent import PatternAgent
    from src.response_loop.reviewer import Reviewer

    registry = SourceRegistry()
    store = VectorStore()
    retriever = Retriever(store, get_embedder(), registry)
    controller = Controller(
        FactsAgent(FactsAnswerGenerator(retriever, registry=registry)),
        PatternAgent(session_factory),
        ComplianceAgent(registry=registry),
        composer=Composer(registry),
        reviewer=Reviewer(store, registry),
        canonical=CanonicalStoreLookup(session_factory),  # task 4.6
    )
    return QuestionProcessor(controller, session_factory)
