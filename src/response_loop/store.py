"""
store.py — the question queue and the versioned draft store (plan task 3.13, arch §5.1, ADR-10).

    await claim_for_processing(session, question_id)       # pending -> processing, once
    await save_outcome(session, outcome)                   # the Controller's result: drafts, status, actions
    await create_draft_version(session, qid, origin=..., fields=...)   # refinement and human edit (3.11, 3.15)
    await list_queue(session)                              # what a person has to look at, P1 first

**Drafts are immutable versions (ADR-10).** A rework, a refinement and a human edit each add a ``Draft`` row
linked to the one it replaced (``parent_draft_id``, ``version``, ``origin``); the old row is never changed
except that ``is_current`` moves. A partial unique index allows exactly one current draft per question and a
unique ``(question_id, version)`` stops two writers taking the same number. Approval (task 3.15) binds to one
version and its text hash, so what the system wrote and what a person sent stay separate in the trail.

Every write function commits (each is one unit of work), so a caller never leaves a half-saved lineage. Only
redacted text, flag names, statuses and counts are stored: never a PII span. ``ActionLog`` records what was
done and by whom (``controller`` or a user id).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import canonical_store
from src.core.clock import Clock, system_clock
from src.core.db import ActionLog, Draft, FeeExplainer, Question
from src.core.logging import get_logger
from src.response_loop.controller import DraftStep, Outcome
from src.response_loop.signal_tracker import record_cluster_event, update_signal

log = get_logger(__name__)

QUESTION_STATUSES = ("pending", "processing", "drafted", "needs_human", "closed")
ORIGINS = ("composed", "rework", "refinement", "human_edit")
ACTIONS = ("approve", "edit", "reject", "refine", "rework")
#: Controller outcome -> question status. ``flagged`` is drafted: the draft is in the queue, marked unsendable.
STATUS_FOR_OUTCOME = {"ready": "drafted", "flagged": "drafted", "needs_human": "needs_human"}
CONTROLLER = "controller"


class StaleDraft(Exception):  # noqa: N818 - a lost race, not an error
    """Another writer made the next version first (or the question has no such draft)."""


@dataclass(frozen=True)
class QueueItem:
    question_id: str
    text: str
    status: str
    received_at: datetime
    session_id: str | None
    cluster_key: str | None
    compliance_flags: tuple[str, ...]
    draft_id: str | None
    version: int | None
    draft_type: str | None
    priority: str | None
    team: str | None
    reviewer_status: str | None
    incomplete_checks: tuple[str, ...]
    approval_status: str | None
    #: The canonical explainer the current draft reuses, and whether it is still active (task 4.8).
    canonical_explainer_id: str | None = None
    canonical_active: bool | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _csv(values: Any) -> str | None:
    items = [str(v) for v in values]
    return ",".join(items) or None


def _split(value: str | None) -> tuple[str, ...]:
    return tuple(v for v in (value or "").split(",") if v)


# ── Questions ─────────────────────────────────────────────────────────────────


async def get_question(session: AsyncSession, question_id: str) -> Question | None:
    return await session.get(Question, question_id)


async def claim_for_processing(
    session: AsyncSession, question_id: str, *, now: datetime | None = None
) -> bool:
    """``pending`` -> ``processing`` in one statement. False if it was not pending (already claimed or done),
    so two workers cannot run the same question (task 3.19 resets a stale claim)."""
    result = await session.execute(
        update(Question)
        .where(Question.question_id == question_id, Question.status == "pending")
        .values(status="processing", processing_started_at=now or _now())
    )
    await session.commit()
    return result.rowcount == 1  # type: ignore[attr-defined]


async def set_status(session: AsyncSession, question_id: str, status: str) -> None:
    if status not in QUESTION_STATUSES:
        raise ValueError(f"unknown question status {status!r}")
    await session.execute(
        update(Question).where(Question.question_id == question_id).values(status=status)
    )
    await session.commit()


# ── Draft versions ────────────────────────────────────────────────────────────


async def current_draft(session: AsyncSession, question_id: str) -> Draft | None:
    return (
        await session.execute(
            select(Draft).where(Draft.question_id == question_id, Draft.is_current.is_(True))
        )
    ).scalar_one_or_none()


async def draft_history(session: AsyncSession, question_id: str) -> list[Draft]:
    """Every version of a question's reply, oldest first."""
    rows = await session.execute(
        select(Draft).where(Draft.question_id == question_id).order_by(Draft.version)
    )
    return list(rows.scalars())


async def create_draft_version(
    session: AsyncSession,
    question_id: str,
    *,
    origin: str,
    fields: dict[str, Any],
    expected_parent: str | None = None,
    commit: bool = True,
) -> Draft:
    """Add the next version and make it current; the previous current row is kept, no longer current.

    ``expected_parent`` is the draft the caller saw as current: if it is no longer current the call raises
    ``StaleDraft`` and changes nothing (optimistic concurrency, edge-cases 3.20 and 5.2).
    """
    if origin not in ORIGINS:
        raise ValueError(f"unknown draft origin {origin!r}")
    current = await current_draft(session, question_id)
    if expected_parent is not None and (current is None or current.draft_id != expected_parent):
        raise StaleDraft(question_id)
    version = (
        await session.execute(
            select(func.coalesce(func.max(Draft.version), 0)).where(
                Draft.question_id == question_id
            )
        )
    ).scalar_one() + 1
    explainer_id = fields.get("canonical_explainer_id")
    if explainer_id and not await _lineage_used(session, question_id, explainer_id):
        # Offered once per draft lineage (task 4.8): the first version that uses it, not every rework, refinement
        # or edit that carries it on.
        await canonical_store.increment_offered(session, explainer_id)
    try:
        if current is not None:
            current.is_current = False
            await session.flush()  # free the one-current slot before the new row takes it
        draft = Draft(
            question_id=question_id,
            parent_draft_id=current.draft_id if current else None,
            version=version,
            origin=origin,
            is_current=True,
            **fields,
        )
        session.add(draft)
        await session.flush()
    except IntegrityError as exc:  # two writers took the same version
        await session.rollback()
        raise StaleDraft(question_id) from exc
    if commit:
        await session.commit()
    return draft


async def _lineage_used(session: AsyncSession, question_id: str, explainer_id: str) -> bool:
    """Whether an earlier version of this question's lineage already used the explainer."""
    return bool(
        await session.scalar(
            select(func.count())
            .select_from(Draft)
            .where(Draft.question_id == question_id, Draft.canonical_explainer_id == explainer_id)
        )
    )


# ── Actions ───────────────────────────────────────────────────────────────────


async def add_action(
    session: AsyncSession,
    question_id: str,
    action: str,
    actor: str,
    *,
    draft_id: str | None = None,
    detail: str | None = None,
    round_: int = 0,
    now: datetime | None = None,
    commit: bool = True,
) -> ActionLog:
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    entry = ActionLog(
        question_id=question_id,
        draft_id=draft_id,
        action=action,
        actor=actor,
        detail=detail,
        round=round_,
        acted_at=now or _now(),
    )
    session.add(entry)
    await session.flush()
    if commit:
        await session.commit()
    return entry


async def list_actions(session: AsyncSession, question_id: str) -> list[ActionLog]:
    rows = await session.execute(
        select(ActionLog).where(ActionLog.question_id == question_id).order_by(ActionLog.acted_at)
    )
    return list(rows.scalars())


# ── The Controller's outcome ──────────────────────────────────────────────────


def _reviewer_status(step: DraftStep, *, last: bool, outcome_status: str) -> str:
    if last and outcome_status == "flagged":
        return "flagged"
    if step.failures:
        return "hard_fail"
    if step.review is None:
        return "pending"  # no Reviewer ran (a needs_human draft has nothing to review)
    return {"pass": "pass", "unavailable": "unavailable", "fail": "hard_fail"}[step.review.status]


def draft_fields(outcome: Outcome, step: DraftStep, *, index: int, last: bool) -> dict[str, Any]:
    """The ``Draft`` columns for one step of the flow."""
    d = step.draft
    agg = outcome.aggregate
    note = d.routing
    return {
        "reply_text": d.reply_text or "",
        "draft_type": d.draft_type,
        "citation_url": d.citation_url,
        "last_checked": d.last_checked,
        "citation_snapshot": json.dumps(d.snapshot, sort_keys=True) if d.snapshot else None,
        "canonical_explainer_id": d.canonical_explainer_id,
        "routing_team": note.team,
        "routing_priority": note.priority,
        "routing_reason": note.text,
        "facts_status": agg.facts.status,
        "pattern_classification": agg.pattern.classification,
        "composer_source": d.composer_source,
        "reviewer_status": _reviewer_status(step, last=last, outcome_status=outcome.status),
        "reviewer_flags": _csv(step.failures),
        "incomplete_checks": _csv(outcome.incomplete_checks) if last else None,
        "rework_count": sum(1 for s in outcome.steps[: index + 1] if s.origin == "rework"),
        "refinement_round": 0,
        "approval_status": "pending",
    }


async def save_outcome(
    session: AsyncSession, outcome: Outcome, *, clock: Clock = system_clock
) -> list[Draft]:
    """Store everything the Controller produced for one question, in one commit.

    One ``Draft`` per version (the composed draft, then the rework if there was one), the rework logged as an
    action of ``controller``, and the question's ``cluster_key``, ``compliance_flags`` and status updated.
    A question the Controller already saved drafts for continues its lineage (a re-run after a crash).
    The question's cluster key is also logged as a ``QuestionClusterEvent`` (task 4.1) in the same commit.
    """
    agg = outcome.aggregate
    question = await get_question(session, agg.question_id)
    if question is None:
        raise LookupError(f"no question {agg.question_id}")
    saved: list[Draft] = []
    for index, step in enumerate(outcome.steps):
        draft = await create_draft_version(
            session,
            agg.question_id,
            origin=step.origin,
            fields=draft_fields(outcome, step, index=index, last=index == len(outcome.steps) - 1),
            commit=False,
        )
        if step.origin == "rework":
            before = outcome.steps[index - 1]
            await add_action(
                session,
                agg.question_id,
                "rework",
                CONTROLLER,
                draft_id=draft.draft_id,
                detail=",".join(before.failures) or "rework",
                round_=index,
                commit=False,
            )
        saved.append(draft)
    question.cluster_key = agg.pattern.cluster_key
    event = await record_cluster_event(session, question, agg.pattern, clock=clock)
    await update_signal(session, event, clock=clock)
    question.compliance_flags = _csv(agg.compliance.flags)
    question.status = STATUS_FOR_OUTCOME[outcome.status]
    question.processing_started_at = None
    await session.commit()
    log.info(
        "outcome_saved",
        category="response_loop",
        question_id=agg.question_id,
        status=question.status,
        versions=len(saved),
    )
    return saved


# ── The queue ─────────────────────────────────────────────────────────────────


async def list_queue(
    session: AsyncSession,
    statuses: tuple[str, ...] = ("drafted", "needs_human"),
    *,
    limit: int = 50,
) -> list[QueueItem]:
    """Questions waiting for a person, most urgent first (P1, P2, P3, then oldest), with their current draft."""
    stmt = (
        select(Question, Draft, FeeExplainer)
        .outerjoin(Draft, (Draft.question_id == Question.question_id) & Draft.is_current.is_(True))
        .outerjoin(FeeExplainer, FeeExplainer.explainer_id == Draft.canonical_explainer_id)
        .where(Question.status.in_(statuses))
        .order_by(
            func.coalesce(Draft.routing_priority, "P9"), Question.received_at, Question.question_id
        )
        .limit(limit)
    )
    items = []
    for q, d, explainer in (await session.execute(stmt)).all():
        items.append(
            QueueItem(
                question_id=q.question_id,
                text=q.text_redacted,
                status=q.status,
                received_at=q.received_at,
                session_id=q.session_id,
                cluster_key=q.cluster_key,
                compliance_flags=_split(q.compliance_flags),
                draft_id=d.draft_id if d else None,
                version=d.version if d else None,
                draft_type=d.draft_type if d else None,
                priority=d.routing_priority if d else None,
                team=d.routing_team if d else None,
                reviewer_status=d.reviewer_status if d else None,
                incomplete_checks=_split(d.incomplete_checks) if d else (),
                approval_status=d.approval_status if d else None,
                canonical_explainer_id=d.canonical_explainer_id if d else None,
                canonical_active=(
                    canonical_store.is_active(explainer)
                    if d is not None and d.canonical_explainer_id and explainer is not None
                    else (False if d is not None and d.canonical_explainer_id else None)
                ),
            )
        )
    return items
