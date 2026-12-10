"""
signal_tracker.py — logs each question's cluster key for the support signal (plan task 4.1, arch §7).

    await record_cluster_event(session, question, pattern, clock=clock)   # adds a row; the caller commits
    await update_signal(session, event, clock=clock)                       # opens or updates the signal (4.2)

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

from datetime import datetime, timedelta
from pathlib import Path

import yaml
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.clock import Clock, system_clock
from src.core.db import Question, QuestionClusterEvent, SupportSignal, SupportSignalEvent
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


# ── The threshold detector (task 4.2) ─────────────────────────────────────────

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "support_signal.yaml"


class SignalConfig(BaseModel):
    version: int = 1
    threshold: int = Field(default=5, ge=1)
    window_days: int = Field(default=7, ge=1)


def load_signal_config(path: Path = CONFIG_PATH) -> SignalConfig:
    with open(path, encoding="utf-8") as f:
        return SignalConfig.model_validate(yaml.safe_load(f))


async def count_in_window(
    session: AsyncSession,
    key: str,
    taxonomy_version: int,
    now: datetime,
    cfg: SignalConfig,
) -> tuple[list[str], datetime]:
    """Ids of the counted events for *key* in ``[now - window, now]``, and the start of that window.

    The window slides: an event exactly ``window_days`` old counts, one a minute older does not (edge-case
    4.1). The upper bound includes ``now`` because the event that triggered the check is stamped ``now``.
    Events from another taxonomy version never count. Events at or before the end of a signal already
    consumed for this key are not counted again, so a reported burst cannot reopen its own signal.
    """
    start = now - timedelta(days=cfg.window_days)
    consumed_until = await session.scalar(
        select(func.max(SupportSignal.window_end)).where(
            SupportSignal.cluster_key == key,
            SupportSignal.taxonomy_version == taxonomy_version,
            SupportSignal.consumed.is_(True),
        )
    )
    conditions = [
        QuestionClusterEvent.cluster_key == key,
        QuestionClusterEvent.taxonomy_version == taxonomy_version,
        QuestionClusterEvent.counted.is_(True),
        QuestionClusterEvent.occurred_at >= start,
        QuestionClusterEvent.occurred_at <= now,
    ]
    if consumed_until is not None:
        conditions.append(QuestionClusterEvent.occurred_at > consumed_until)
    ids = (
        (
            await session.execute(
                select(QuestionClusterEvent.event_id)
                .where(*conditions)
                .order_by(QuestionClusterEvent.occurred_at)
            )
        )
        .scalars()
        .all()
    )
    return list(ids), start


async def update_signal(
    session: AsyncSession,
    event: QuestionClusterEvent | None,
    *,
    clock: Clock = system_clock,
    cfg: SignalConfig | None = None,
) -> SupportSignal | None:
    """After an event: open the key's signal at the threshold, or raise an open one's peak. No commit.

    One open row per key and taxonomy version (arch §7 rule 3). While open it keeps the **peak** count and the
    window of that peak, never lowered, so a burst that fell below the threshold before the pulse still
    appears (edge-case 4.2). ``other`` and ``generic_feedback`` never get here (4.1 logs no event for them).
    A repeat that was not counted changes nothing.
    """
    if event is None or not event.counted:
        return None
    cfg = cfg or load_signal_config()
    now = clock.now()
    event_ids, start = await count_in_window(
        session, event.cluster_key, event.taxonomy_version, now, cfg
    )
    count = len(event_ids)
    open_signal = (
        await session.execute(
            select(SupportSignal).where(
                SupportSignal.cluster_key == event.cluster_key,
                SupportSignal.taxonomy_version == event.taxonomy_version,
                SupportSignal.consumed.is_(False),
            )
        )
    ).scalar_one_or_none()
    if open_signal is None:
        if count < cfg.threshold:
            return None
        open_signal = SupportSignal(
            question_cluster_label=event.cluster_key,
            cluster_key=event.cluster_key,
            taxonomy_version=event.taxonomy_version,
            consumed=False,
            occurrence_count=count,
            window_start=start,
            window_end=now,
        )
        session.add(open_signal)
        await session.flush()  # the signal id is needed for the links
        await _link_events(session, open_signal, event_ids)
        log.info(
            "support_signal_opened",
            category="response_loop",
            cluster_key=event.cluster_key,
            count=count,
        )
    elif count > open_signal.occurrence_count:
        open_signal.occurrence_count = count
        open_signal.window_start = start
        open_signal.window_end = now
        await _link_events(session, open_signal, event_ids)
        log.info(
            "support_signal_peak",
            category="response_loop",
            cluster_key=event.cluster_key,
            count=count,
        )
    return open_signal


async def _link_events(session: AsyncSession, signal: SupportSignal, event_ids: list[str]) -> None:
    """Make the signal's links exactly the events behind its (new) peak count."""
    await session.execute(
        delete(SupportSignalEvent).where(SupportSignalEvent.signal_id == signal.signal_id)
    )
    session.add_all(SupportSignalEvent(signal_id=signal.signal_id, event_id=e) for e in event_ids)
