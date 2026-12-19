"""
review_reset.py - a one-time clean slate for the review side of the weekly loop.

A first run is capped to the newest ``REVIEW_BACKFILL_MAX`` reviews only while nothing is stored. When
an earlier run stored the whole backlog (before the cap, or a run that was killed half way), the cap
cannot shrink it.  Setting ``RESET_REVIEWS_ON_START=true`` for one deploy clears the unpublished review
data at startup so the next run backfills the newest reviews again.

Safety: it refuses when any real pulse exists (previews do not count), because themes and windows are the evidence
behind a pulse.  It never touches sources, alerts, questions, drafts or the run history.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.db import Pulse, PulseWindow, Review, ReviewLabel, Theme, ThemeReview
from src.core.logging import get_logger

log = get_logger(__name__)

REFUSED = "pulse_exists"


async def reset_unpublished_reviews(session: AsyncSession) -> dict[str, int | str]:
    """Delete every stored review, label, theme and window. Returns counts, or ``{"refused": ...}``."""
    pulses = (
        await session.execute(
            select(func.count()).select_from(Pulse).where(Pulse.status != "preview")
        )
    ).scalar_one()  # a preview claims no window
    if pulses:
        log.warning("reviews_reset_refused", category="review", reason=REFUSED, pulses=pulses)
        return {"refused": REFUSED}
    counts: dict[str, int | str] = {}
    for name, model in (
        ("theme_reviews", ThemeReview),
        ("review_labels", ReviewLabel),
        ("themes", Theme),
        ("reviews", Review),
        ("windows", PulseWindow),
    ):
        result = await session.execute(delete(model))
        counts[name] = result.rowcount or 0
    await session.commit()
    log.warning("reviews_reset_done", category="review", **counts)
    return counts
