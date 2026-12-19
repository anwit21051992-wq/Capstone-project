"""The one-time review reset (RESET_REVIEWS_ON_START)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select

from src.core.db import Pulse, PulseWindow, Review
from src.weekly_loop.review_reset import REFUSED, reset_unpublished_reviews


async def count(session, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def add_reviews(session, n: int = 3) -> None:
    session.add_all(
        Review(hashed_store_id=f"h{i}", rating=4, text_redacted="ok", review_date=date(2026, 12, 1))
        for i in range(n)
    )
    await session.commit()


async def test_it_clears_the_stored_reviews(db_session):
    await add_reviews(db_session)
    result = await reset_unpublished_reviews(db_session)
    assert result["reviews"] == 3
    assert await count(db_session, Review) == 0


async def test_it_refuses_when_a_pulse_has_been_published(db_session):
    await add_reviews(db_session)
    window = PulseWindow(window_start=_t(), window_end=_t())
    db_session.add(window)
    await db_session.flush()
    db_session.add(
        Pulse(pulse_window_id=window.pulse_window_id, status="published", content="x", word_count=1)
    )
    await db_session.commit()
    assert await reset_unpublished_reviews(db_session) == {"refused": REFUSED}
    assert await count(db_session, Review) == 3


async def test_a_preview_does_not_block_it(db_session):
    await add_reviews(db_session)
    db_session.add(Pulse(pulse_window_id=None, status="preview", content="x", word_count=1))
    await db_session.commit()
    result = await reset_unpublished_reviews(db_session)
    assert result["reviews"] == 3 and await count(db_session, Pulse) == 1


def _t():
    from datetime import UTC, datetime

    return datetime(2026, 12, 1, tzinfo=UTC)


async def test_the_flag_clears_the_reviews_when_the_app_starts(db_session, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from src.core.config import settings
    from src.interface.api import create_app

    await add_reviews(db_session)
    monkeypatch.setattr(settings, "reset_reviews_on_start", True)
    app = create_app(
        session_factory=async_sessionmaker(db_session.bind, expire_on_commit=False), token="t"
    )
    async with app.router.lifespan_context(app):
        pass
    db_session.expire_all()
    assert await count(db_session, Review) == 0
