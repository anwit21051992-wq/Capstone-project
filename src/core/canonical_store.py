"""
canonical_store.py — the store of published fee explainers (plan task 4.5, arch §7 and §8.6).

    await publish_canonical(session, row, now=now)       # the weekly loop: retire the old one, add the new
    await active_for_topic(session, "exit_load")         # what the Controller matches against (task 4.6)
    await retire(session, explainer_id, now=now)         # the admin action
    await increment_offered(session, explainer_id)       # a draft used it (task 4.8)
    await increment_reuse(session, explainer_id)         # such a draft was approved (task 4.8)

A row of ``fee_explainer`` is **canonical** while ``is_canonical`` is true. Retiring sets ``is_canonical`` false
and ``retired_at``; a row is never deleted, so a draft that points at it keeps a readable record. A manual
preview's explainer is stored with ``is_canonical`` false and is never active. **One active canonical per fee
topic** is enforced twice: ``publish_canonical`` retires the previous one in the same transaction, and a partial
unique index on ``fee_topic`` (where ``is_canonical``) makes the database refuse a second.

Nothing here commits: the caller owns the transaction (the weekly publisher does it inside the claim
savepoint, so a rolled-back run leaves the previous canonical in place). The counts are changed with a single
``UPDATE ... SET n = n + 1`` so two drafts cannot lose an increment.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.db import Draft, FeeExplainer


class ExplainerNotFound(LookupError):  # noqa: N818 - a plain "no such row"
    pass


class AlreadyRetired(Exception):  # noqa: N818 - a state, not a fault
    pass


def is_active(row: FeeExplainer) -> bool:
    return bool(row.is_canonical) and row.retired_at is None


async def get(session: AsyncSession, explainer_id: str) -> FeeExplainer | None:
    return await session.get(FeeExplainer, explainer_id)


async def active_for_topic(session: AsyncSession, fee_topic: str) -> FeeExplainer | None:
    """The one active canonical explainer for *fee_topic*, or None."""
    return (
        await session.execute(
            select(FeeExplainer).where(
                FeeExplainer.fee_topic == fee_topic,
                FeeExplainer.is_canonical.is_(True),
                FeeExplainer.retired_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def list_active(session: AsyncSession) -> list[FeeExplainer]:
    """Every active canonical explainer, by topic."""
    rows = await session.execute(
        select(FeeExplainer)
        .where(FeeExplainer.is_canonical.is_(True), FeeExplainer.retired_at.is_(None))
        .order_by(FeeExplainer.fee_topic)
    )
    return list(rows.scalars())


async def list_retired(session: AsyncSession) -> list[FeeExplainer]:
    """Explainers that were canonical and have been retired, newest retirement first."""
    rows = await session.execute(
        select(FeeExplainer)
        .where(FeeExplainer.retired_at.is_not(None))
        .order_by(FeeExplainer.retired_at.desc(), FeeExplainer.fee_topic)
    )
    return list(rows.scalars())


async def publish_canonical(
    session: AsyncSession, row: FeeExplainer, *, now: datetime
) -> FeeExplainer:
    """Make *row* the canonical explainer of its topic and retire the previous one. Does not commit.

    *now* is naive UTC, like the other ``fee_explainer`` timestamps.
    """
    await session.execute(
        update(FeeExplainer)
        .where(FeeExplainer.fee_topic == row.fee_topic, FeeExplainer.is_canonical.is_(True))
        .values(is_canonical=False, retired_at=now)
    )
    row.is_canonical = True
    row.published_at = now
    row.retired_at = None
    session.add(row)
    return row


async def retire(session: AsyncSession, explainer_id: str, *, now: datetime) -> FeeExplainer:
    """Retire an active explainer (the admin action). Does not commit.

    Raises ``ExplainerNotFound`` or ``AlreadyRetired``. Retiring is final: the topic has no canonical until the
    weekly loop publishes the next one, and the Controller then matches nothing for it.
    """
    row = await get(session, explainer_id)
    if row is None:
        raise ExplainerNotFound(explainer_id)
    if not is_active(row):
        raise AlreadyRetired(explainer_id)
    row.is_canonical = False
    row.retired_at = now
    await session.flush()
    return row


async def pending_drafts_using(session: AsyncSession, explainer_id: str) -> int:
    """Current drafts that use this explainer and still wait for a decision (they cannot be approved once it is
    retired, task 4.8). Shown as a warning before an admin retires it."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(Draft)
            .where(
                Draft.canonical_explainer_id == explainer_id,
                Draft.is_current.is_(True),
                Draft.approval_status == "pending",
            )
        )
        or 0
    )


async def _bump(session: AsyncSession, explainer_id: str, column: str) -> None:
    col = getattr(FeeExplainer, column)
    result = await session.execute(
        update(FeeExplainer)
        .where(FeeExplainer.explainer_id == explainer_id)
        .values({column: col + 1})
    )
    if not result.rowcount:
        raise ExplainerNotFound(explainer_id)


async def increment_offered(session: AsyncSession, explainer_id: str) -> None:
    """A draft used this explainer when it was composed. Does not commit."""
    await _bump(session, explainer_id, "offered_count")


async def increment_reuse(session: AsyncSession, explainer_id: str) -> None:
    """A draft that used this explainer was approved. Does not commit."""
    await _bump(session, explainer_id, "reuse_count")
