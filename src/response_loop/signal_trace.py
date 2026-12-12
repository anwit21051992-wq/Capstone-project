"""
signal_trace.py — what a pulse's support signals stand on (plan task 4.4, arch §7 and §10.4).

    details = await pulse_signals(session, pulse_id)     # None when there is no such pulse

Each signal comes back with its key, peak count and window (the same numbers the pulse text prints) and the
**redacted questions** behind that peak, oldest first, through the links ``update_signal`` keeps in
``support_signal_event``. The questions are for the app view only: the Google Doc and the Gmail draft carry the
key, count and window and never any question text. Every question here is already PII-redacted (task 3.1), and
no session id is returned.

A published pulse shows the signals it consumed. A **preview** pulse consumes none, so it shows the signals that
are open now for its taxonomy version (``consumed`` is false), which is what a mid-week demo wants to see.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.db import (
    Pulse,
    Question,
    QuestionClusterEvent,
    SupportSignal,
    SupportSignalEvent,
)

DEFAULT_LIMIT = 50


@dataclass(frozen=True)
class QuestionRef:
    question_id: str
    text: str
    received_at: datetime | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "text": self.text,
            "received_at": self.received_at.isoformat() if self.received_at else None,
        }


@dataclass(frozen=True)
class SignalDetail:
    signal_id: str
    cluster_key: str
    count: int
    window_start: datetime
    window_end: datetime
    consumed: bool
    taxonomy_version: int
    questions: tuple[QuestionRef, ...]
    total_questions: int  # may exceed len(questions) when the list was limited

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "cluster_key": self.cluster_key,
            "count": self.count,
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "consumed": self.consumed,
            "taxonomy_version": self.taxonomy_version,
            "total_questions": self.total_questions,
            "questions": [q.to_dict() for q in self.questions],
        }


async def _questions(
    session: AsyncSession, signal_id: str, limit: int
) -> tuple[tuple[QuestionRef, ...], int]:
    total = await session.scalar(
        select(func.count())
        .select_from(SupportSignalEvent)
        .where(SupportSignalEvent.signal_id == signal_id)
    )
    rows = await session.execute(
        select(Question.question_id, Question.text_redacted, Question.received_at)
        .join(QuestionClusterEvent, QuestionClusterEvent.question_id == Question.question_id)
        .join(SupportSignalEvent, SupportSignalEvent.event_id == QuestionClusterEvent.event_id)
        .where(SupportSignalEvent.signal_id == signal_id)
        .order_by(QuestionClusterEvent.occurred_at, Question.question_id)
        .limit(limit)
    )
    return tuple(QuestionRef(*r) for r in rows.all()), int(total or 0)


async def open_signal_details(
    session: AsyncSession, taxonomy_version: int, *, limit: int = DEFAULT_LIMIT
) -> list[SignalDetail]:
    """The signals still open (not yet reported by a published pulse) for one taxonomy version, with their questions."""
    signals = (
        (
            await session.execute(
                select(SupportSignal)
                .where(
                    SupportSignal.consumed.is_(False),
                    SupportSignal.taxonomy_version == taxonomy_version,
                )
                .order_by(SupportSignal.occurrence_count.desc(), SupportSignal.cluster_key)
            )
        )
        .scalars()
        .all()
    )
    out = []
    for s in signals:
        questions, total = await _questions(session, s.signal_id, limit)
        out.append(
            SignalDetail(
                s.signal_id, s.cluster_key, s.occurrence_count, s.window_start, s.window_end,
                s.consumed, s.taxonomy_version, questions, total,
            )
        )  # fmt: skip
    return out


async def pulse_signals(
    session: AsyncSession, pulse_id: str, *, limit: int = DEFAULT_LIMIT
) -> list[SignalDetail] | None:
    """The signals of one pulse with their redacted questions, largest first; None for an unknown pulse."""
    pulse = await session.get(Pulse, pulse_id)
    if pulse is None:
        return None
    if pulse.status == "preview":
        where = [
            SupportSignal.consumed.is_(False),
            SupportSignal.taxonomy_version == pulse.taxonomy_version,
        ]
    else:
        where = [SupportSignal.target_pulse_id == pulse_id]
    signals = (
        (
            await session.execute(
                select(SupportSignal)
                .where(*where)
                .order_by(SupportSignal.occurrence_count.desc(), SupportSignal.cluster_key)
            )
        )
        .scalars()
        .all()
    )
    out = []
    for s in signals:
        questions, total = await _questions(session, s.signal_id, limit)
        out.append(
            SignalDetail(
                s.signal_id,
                s.cluster_key,
                s.occurrence_count,
                s.window_start,
                s.window_end,
                s.consumed,
                s.taxonomy_version,
                questions,
                total,
            )
        )
    return out
