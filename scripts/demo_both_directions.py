#!/usr/bin/env python
"""
demo_both_directions.py — show both cross-loop directions working in sequence (plan task 4.11).

    Direction 1  Support -> Product: the same question five times in seven days opens a support signal,
                 and the weekly loop's pulse reports it (a MANUAL PREVIEW: it reads open signals and
                 consumes none, so the demo can be repeated).
    Direction 2  Product -> Support: a fee explainer is published as the canonical answer, then a
                 differently worded question gets a reply that reuses it and shows its id; approving it
                 counts one offered and one reuse. A retire then blocks a still-open draft.

Two modes, both on a SCRATCH database (never the app database):

    python scripts/demo_both_directions.py                  # offline: fake agents, no model, no Google
    python scripts/demo_both_directions.py --live           # real agents and a real weekly preview

``--live`` needs the Groq/OpenAI key and Chroma store, and for Direction 1 real review history in the
scratch database (open decision 3, the backfill: load it with scripts/run_weekly.py or ingest_reviews.py
into the same --db first). It paces live questions to stay under the per-minute token limit (--pace).
Only redacted text, keys, counts and ids are printed. See Docs/demo-both-directions.md for the runbook.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from src.core import canonical_store  # noqa: E402
from src.core.clock import FrozenClock  # noqa: E402
from src.core.db import Base, FeeExplainer, Pulse, Question  # noqa: E402
from src.core.registry import SourceRegistry  # noqa: E402
from src.response_loop.approval import ApprovalGate, GateError  # noqa: E402
from src.response_loop.canonical_lookup import CanonicalStoreLookup  # noqa: E402
from src.response_loop.compliance_agent import ComplianceResult  # noqa: E402
from src.response_loop.composer import Composer  # noqa: E402
from src.response_loop.controller import Controller  # noqa: E402
from src.response_loop.facts_agent import FactsResult  # noqa: E402
from src.response_loop.intake import QuestionIntake  # noqa: E402
from src.response_loop.pattern_agent import PatternResult  # noqa: E402
from src.response_loop.reviewer import Reviewer  # noqa: E402
from src.response_loop.signal_tracker import (  # noqa: E402
    load_signal_config,
    record_cluster_event,
    update_signal,
)
from src.response_loop.store import current_draft  # noqa: E402
from src.weekly_loop.support_signals import open_signals  # noqa: E402

KEY = "fees_charges:exit_load"
REGISTRY = SourceRegistry()
MID = REGISTRY.get_scheme("hdfc-mid-cap").source_url
SMALL = REGISTRY.get_scheme("hdfc-small-cap").source_url
DEMO_CONTENT = (
    "- HDFC Mid Cap has an exit load of 1% if redeemed within 1 year.\n"
    "- HDFC Small Cap has an exit load of 1% if redeemed within 1 year."
)
QUESTION = "If I sell my units early, will there be any exit load to pay?"


def step(title: str) -> None:
    print(f"\n=== {title} ===")


class _Agent:
    def __init__(self, result):
        self.result = result

    async def run(self, q):
        return self.result

    async def scan_inbound(self, q):
        return self.result

    async def scan_outbound(self, d):
        return self.result


def offline_controller(factory) -> Controller:
    """Fake edges (Facts, Pattern, Compliance); the real Controller, lookup, Composer, Reviewer and gate."""
    facts = FactsResult(
        "answered", answer="The exit load of HDFC Mid Cap is 1% if redeemed within 1 year.",
        citation_url=MID, last_checked="2026-12-01",
        snapshot={"source_url": MID, "chunks": [{"chunk_id": "c1", "content_hash": "h1"}]}, source="demo",
    )  # fmt: skip
    pattern = PatternResult(
        "recurring", cluster_key=KEY, count=6, comparison=(4, 5, None), prior_weeks=2
    )

    class NoModel:  # the Composer's template path only; this must never be called
        provider_name = "mock"

        async def generate(self, *a, **k):
            raise AssertionError("offline demo must not call a model")

    return Controller(
        _Agent(facts), _Agent(pattern), _Agent(ComplianceResult("clean")),
        canonical=CanonicalStoreLookup(factory), composer=Composer(REGISTRY, llm=NoModel()),
        reviewer=Reviewer(None, REGISTRY),
    )  # fmt: skip


async def direction_one(factory, live: bool, now: datetime) -> bool:
    step("Direction 1: Support -> Product")
    cfg = load_signal_config()
    print(
        f"Rule: {cfg.threshold} counted questions with the same cluster key in {cfg.window_days} days."
    )
    async with factory() as session:
        for n in range(cfg.threshold):
            clock = FrozenClock(now - timedelta(days=6 - n))
            q = Question(text_redacted=f"demo question {n}", session_id=f"demo-{n}")
            session.add(q)
            await session.flush()
            ev = await record_cluster_event(
                session, q, PatternResult("recurring", cluster_key=KEY), clock=clock
            )
            sig = await update_signal(session, ev, clock=clock, cfg=cfg)
            print(
                f"  day -{6 - n}: question {n + 1} logged; signal {'OPEN' if sig else 'not yet open'}"
            )
        await session.commit()
        signals = await open_signals(session, sig.taxonomy_version if sig else 2)
    for s in signals:
        print(
            f"Open signal: {s.cluster_key}, {s.count} questions, {s.window_start:%d %b} to {s.window_end:%d %b}"
        )
    if not signals:
        print("No signal opened: the demo cannot continue.")
        return False
    if not live:
        print(
            "(offline: the pulse itself needs real review history; run with --live for the preview)"
        )
        return True
    from src.weekly_loop.weekly_pipeline import WeeklyPipeline

    async with factory() as session:
        result = await WeeklyPipeline().run(session, trigger="manual", actor="demo")  # type: ignore[arg-type]
        print(f"Manual preview run: {result.outcome}")
        pulse = (
            (
                await session.execute(
                    select(Pulse)
                    .where(Pulse.status == "preview")
                    .order_by(Pulse.generated_at.desc())
                )
            )
            .scalars()
            .first()
        )
        block = (pulse.content if pulse else "").split("Support signals")
        print("Pulse support block:" if len(block) > 1 else "The preview carries no support block.")
        if len(block) > 1:
            print("Support signals" + block[1])
        still = await open_signals(session, signals[0].taxonomy_version)
        print(
            f"Signals still open after the preview: {len(still)} (a preview consumes none, so this repeats)"
        )
    return True


async def direction_two(factory, live: bool, pace: float) -> None:
    step("Direction 2: Product -> Support")
    now = datetime.now(UTC).replace(tzinfo=None)
    async with factory() as session:
        row = (await canonical_store.list_active(session) or [None])[0]
        if row is None:
            row = FeeExplainer(
                fee_topic="exit_load", content=DEMO_CONTENT, bullet_count=2, source_link_1=MID,
                source_link_2=SMALL, last_checked=date.today(),
            )  # fmt: skip
            await canonical_store.publish_canonical(session, row, now=now)
            await session.commit()
            print(f"Published a DEMO explainer for {row.fee_topic}: {row.explainer_id}")
        else:
            print(f"Using the active explainer for {row.fee_topic}: {row.explainer_id}")
        explainer_id, topic = row.explainer_id, row.fee_topic
    if live:
        from src.response_loop.runtime import build_default_processor

        await asyncio.sleep(pace)
        async with factory() as session:
            q = await QuestionIntake().accept(session, QUESTION, session_id="demo-live")
        await build_default_processor(factory).run(q)
    else:
        async with factory() as session:
            q = await QuestionIntake().accept(session, QUESTION, session_id="demo-offline")
            from src.response_loop.store import claim_for_processing, save_outcome

            await claim_for_processing(session, q.question_id)
            await save_outcome(session, await offline_controller(factory).process(q))
    print(f'Question (not the explainer\'s wording): "{QUESTION}"')
    async with factory() as session:
        d = await current_draft(session, q.question_id)
        print(f"Draft type: {d.draft_type}; canonical id: {d.canonical_explainer_id}")
        print("Reply:\n" + "\n".join("  " + line for line in d.reply_text.splitlines()))
        print(
            "Routing note:\n"
            + "\n".join("  " + line for line in (d.routing_reason or "").splitlines())
        )
        if d.canonical_explainer_id != explainer_id:
            print("The reply did not reuse the explainer (the notes above say why).")
            return
        await ApprovalGate().approve(session, q.question_id, version=d.version, actor="demo")
        row = await session.get(FeeExplainer, explainer_id)
        await session.refresh(row)
        print(f"Approved. {topic}: offered {row.offered_count}, reuse {row.reuse_count}")
    step("Retire while a draft is still open")
    async with factory() as session:
        q2 = await QuestionIntake().accept(session, QUESTION, session_id="demo-retire")
        from src.response_loop.store import claim_for_processing, save_outcome

        await claim_for_processing(session, q2.question_id)
        await save_outcome(session, await offline_controller(factory).process(q2))
        d2 = await current_draft(session, q2.question_id)
        await canonical_store.retire(session, explainer_id, now=now)
        await session.commit()
        try:
            await ApprovalGate().approve(session, q2.question_id, version=d2.version, actor="demo")
        except GateError as exc:
            print(f"Approval refused as expected: {exc.code} (HTTP {exc.status_code})")


async def main(db: Path, live: bool, pace: float) -> int:
    db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    print(f"Scratch database: {db}  |  mode: {'LIVE' if live else 'offline (no model, no Google)'}")
    try:
        if await direction_one(factory, live, datetime.now(UTC)):
            await direction_two(factory, live, pace)
    finally:
        await engine.dispose()
    print(
        "\nDone. Delete the scratch database to start again, or rerun to repeat Direction 1 (previews consume nothing)."
    )
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--db", type=Path, default=Path("data/demo_both_directions.db"))
    ap.add_argument("--live", action="store_true", help="real agents and a real weekly preview")
    ap.add_argument(
        "--pace", type=float, default=15.0, help="seconds to wait before a live question"
    )
    a = ap.parse_args()
    if a.db.exists() and not a.live:
        a.db.unlink()  # the offline demo always starts clean
    sys.exit(asyncio.run(main(a.db, a.live, a.pace)))
