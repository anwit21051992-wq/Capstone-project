"""
support_signals.py — the weekly loop's side of the support signal (plan task 4.3, arch §7 rule 4).

    signals = await open_signals(session, taxonomy_version)       # what the pulse can report
    n = await consume_signals(session, pulse_id, draft.support_signals)   # only inside the claim savepoint

The response loop opens the signals (``src/response_loop/signal_tracker.py``); this module only reads the table
they live in, so the weekly loop never imports the response loop.

**Reading** returns the open rows of the pulse's taxonomy version (keys differ between versions), the highest
count first and then by key so the pulse text is stable. A manual preview reads them and consumes none.

**Consuming** follows the same rule as the review claim: ``consume_signals`` is called inside the savepoint of
the ``persist`` step, after the validators passed, so a blocked or failed run (and a ``claim_mismatch`` roll-back)
leaves every signal open. Only the signals the pulse actually printed are consumed: one left out for the word
cap stays open for the next pulse. A signal whose count changed after it was read is also left open, so the
higher peak is reported next time instead of being lost.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.db import SupportSignal as SignalRow
from src.weekly_loop.pulse_generator import SupportSignal


async def open_signals(session: AsyncSession, taxonomy_version: int) -> tuple[SupportSignal, ...]:
    """The open signals of *taxonomy_version*, largest first."""
    rows = (
        (
            await session.execute(
                select(SignalRow)
                .where(
                    SignalRow.consumed.is_(False), SignalRow.taxonomy_version == taxonomy_version
                )
                .order_by(SignalRow.occurrence_count.desc(), SignalRow.cluster_key)
            )
        )
        .scalars()
        .all()
    )
    return tuple(
        SupportSignal(r.cluster_key, r.occurrence_count, r.window_start, r.window_end, r.signal_id)
        for r in rows
    )


async def consume_signals(
    session: AsyncSession, pulse_id: str, reported: Sequence[SupportSignal]
) -> int:
    """Mark the reported signals consumed by *pulse_id*. Returns how many were consumed. Does not commit."""
    consumed = 0
    for s in reported:
        if s.signal_id is None:
            continue
        result = await session.execute(
            update(SignalRow)
            .where(
                SignalRow.signal_id == s.signal_id,
                SignalRow.consumed.is_(False),
                SignalRow.occurrence_count == s.count,  # unchanged since it was read
            )
            .values(consumed=True, target_pulse_id=pulse_id)
        )
        consumed += result.rowcount or 0
    return consumed
