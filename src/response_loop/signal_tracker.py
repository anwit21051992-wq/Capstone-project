"""
signal_tracker.py — logs each question's cluster key for the support signal (plan task 4.1, arch §7).

    await record_cluster_event(session, question, pattern, clock=clock)   # adds a row; the caller commits

**Which questions log an event.** Only those with a usable key from the Pattern Agent: a key that is in the
current taxonomy and belongs to a reportable theme. ``other`` and ``generic_feedback`` (``not_applicable``) and
an ``unavailable`` Pattern result log nothing, and so does a question rejected at intake (it stores nothing).
Refused, needs-human and low-history questions do log: they are still support demand (arch §7 rule 1).

**De-duplication (arch §7 rule 2).** A repeat from the same ``session_id`` and key within 10 minutes of an
earlier counted event is stored with ``counted = False``. The threshold detector (task 4.2) counts only
``counted`` rows, so a double-click counts once and the audit trail still shows it. A question with no
``session_id`` cannot be matched to anyone, so it always counts.

**One event per question** (a unique ``question_id``): saving the same outcome again after a crash cannot
double-log. The event holds ids, the key, the taxonomy version and the time, never the question text.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.clock import Clock, system_clock
from src.core.db import Question, QuestionClusterEvent
from src.core.logging import get_logger
from src.core.taxonomy import Taxonomy
from src.core.taxonomy import taxonomy as default_taxonomy

log = get_logger(__name__)

DEDUP_WINDOW = timedelta(minutes=10)
#: Pattern classifications that carry no usable key.
NO_KEY_CLASSIFICATIONS = frozenset({"not_applicable", "unavailable"})


def usable_key(pattern: object, tax: Taxonomy = default_taxonomy) -> str | None:
    """The cluster key worth logging, or None. *pattern* is a ``PatternResult``."""
    key = getattr(pattern, "cluster_key", None)
    if not key or getattr(pattern, "classification", None) in NO_KEY_CLASSIFICATIONS:
        return None
    if not tax.is_valid_cluster_key(key):
        return None
    theme = key.split(":", 1)[0]
    return key if tax.themes[theme].reportable else None


async def record_cluster_event(
    session: AsyncSession,
    question: Question,
    pattern: object,
    *,
    clock: Clock = system_clock,
    tax: Taxonomy = default_taxonomy,
) -> QuestionClusterEvent | None:
    """Add the question's event and return it, or None when there is nothing to log. Does not commit."""
    key = usable_key(pattern, tax)
    if key is None:
        return None
    existing = (
        await session.execute(
            select(QuestionClusterEvent).where(
                QuestionClusterEvent.question_id == question.question_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    now = clock.now()
    counted = True
    if question.session_id:
        earlier = await session.scalar(
            select(func.count())
            .select_from(QuestionClusterEvent)
            .where(
                QuestionClusterEvent.session_id == question.session_id,
                QuestionClusterEvent.cluster_key == key,
                QuestionClusterEvent.counted.is_(True),
                QuestionClusterEvent.occurred_at > now - DEDUP_WINDOW,
                QuestionClusterEvent.occurred_at <= now,
            )
        )
        counted = not earlier
    event = QuestionClusterEvent(
        question_id=question.question_id,
        session_id=question.session_id,
        cluster_key=key,
        taxonomy_version=tax.version,
        occurred_at=now,
        counted=counted,
    )
    session.add(event)
    log.info(
        "cluster_event",
        category="response_loop",
        question_id=question.question_id,
        cluster_key=key,
        counted=counted,
    )
    return event
