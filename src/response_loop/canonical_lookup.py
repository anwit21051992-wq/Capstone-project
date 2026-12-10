"""
canonical_lookup.py — the Controller's canonical check, backed by the store (plan task 4.6, arch §8.6).

    controller = Controller(facts, pattern, compliance, canonical=CanonicalStoreLookup(session_factory), ...)

Runs before dispatch, deterministically, with **no model call**:

1. Take the fee topics (``fees_charges`` subtopics) that have an **active** canonical explainer.
2. Test the redacted question against each of those topics' keyword lists (case-insensitive, word boundary,
   ``Taxonomy.match_fee_topics``). A subtopic with no keywords never matches.
3. **Exactly one** topic matches -> a ``CanonicalMatch`` carrying a snapshot of the explainer (id, topic, wording,
   source links, last-checked date). **Zero or several** -> None, the normal flow: two topics in one question
   ("exit load and brokerage") are ambiguous, so no explainer is reused.

Only topics that have an active canonical take part, so a question that names a topic with no explainer plus one
that has one still matches the one that has it (the Composer then covers only what the explainer covers, task 4.7).
A retired explainer and a preview's explainer are never active, so they never match. A lookup that raises is
treated by the Controller as "no match" (it logs and takes the normal flow), never as a failed question.

This module only reads: it imports the store and the taxonomy, never another agent (edge-case 3.8 / task 3.12).
Precedence is the Controller's: an advice or returns flag, or a Facts result that is not usable, still decides
the draft type before a canonical answer can (rules 2 to 6 come before rule 7).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.core import canonical_store as store
from src.core.logging import get_logger
from src.core.taxonomy import Taxonomy
from src.core.taxonomy import taxonomy as default_taxonomy
from src.response_loop.controller import CanonicalMatch

log = get_logger(__name__)

SessionFactory = Callable[[], Any]  # async_sessionmaker: ``async with factory() as session``


def match_topics(
    question: str, active_topics: set[str], tax: Taxonomy = default_taxonomy
) -> list[str]:
    """The active canonical topics whose keywords appear in *question*."""
    return [t for t in tax.match_fee_topics(question) if t in active_topics]


class CanonicalStoreLookup:
    def __init__(self, session_factory: SessionFactory, tax: Taxonomy = default_taxonomy) -> None:
        self._sessions = session_factory
        self._tax = tax

    async def find(self, question: str) -> CanonicalMatch | None:
        async with self._sessions() as session:
            active = {row.fee_topic: row for row in await store.list_active(session)}
        if not active:
            return None
        topics = match_topics(question, set(active), self._tax)
        if len(topics) != 1:
            log.info("canonical_no_match", category="response_loop", matched=len(topics))
            return None
        row = active[topics[0]]
        log.info("canonical_match", category="response_loop", fee_topic=row.fee_topic)
        return CanonicalMatch(
            explainer_id=row.explainer_id,
            fee_topic=row.fee_topic,
            content=row.content,
            source_links=tuple(u for u in (row.source_link_1, row.source_link_2) if u),
            last_checked=row.last_checked,
        )
