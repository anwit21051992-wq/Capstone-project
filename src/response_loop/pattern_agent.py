"""
pattern_agent.py — the Pattern Agent of the response loop (plan task 3.3, arch §8.5).

    result = await PatternAgent(session_factory).run(redacted_question)      # never raises

*"Is this question one many people are asking, and is it growing?"* Two steps, kept apart:

1. **LLM step: label.** The question is mapped to one taxonomy ``cluster_key``. It uses the review
   clusterer's own prompt, parser and label check (``ReviewClusterer.single_prompt`` and friends), so a
   question and a review get the same label for the same words. A very short question that names
   nothing from the taxonomy is ``generic_feedback`` without a model call, as for reviews.
2. **Code step: count and classify.** No model. Counts come from ``review_label`` rows of the **current
   taxonomy version**, joined to ``review.review_date`` (``theme_review`` holds only claimed windows).

Rules, from the real review data (arch §8.5, thresholds in ``config/pattern_thresholds.yaml``):

* **Buckets end at the data horizon**, the latest classified review date, not at "now". Reviews are
  fetched and labelled only by the weekly run; buckets ending "now" turned 12 of 12 keys into
  ``one-off`` on week-old data. The result carries ``data_through`` and ``stale_days``; more than 14
  days stale is ``insufficient_data``.
* **The baseline is the mean of the prior weeks that exist**, never a missing week counted as zero
  (with 3 weeks of data, two flat keys were called ``rising`` otherwise). ``rising`` needs at least 2
  prior weeks, so with 2 weeks of history the most it can say is ``recurring``. A week exists only if
  it lies fully inside the labelled history and has at least one labelled review.
* ``other`` and ``generic_feedback`` are ``not_applicable``: catch-alls are not themes.
* A taxonomy version change leaves no labels under the new version: ``insufficient_data`` until
  relabelled, never counts from another vocabulary.
* **No data is not an error** (edge-case 3.9): ``insufficient_data``, never a crash or a guess.

``unavailable`` means the label step could not run (timeout, rate limit, cut-off reply, no model). The
draft then continues without a pattern, at priority P3 (arch §8.8). A reply cut off by the token cap is
never parsed. The agent only reads ``review`` and ``review_label``, calls no other agent, and logs
counts, never the question.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.clock import Clock, system_clock, to_ist
from src.core.config import settings
from src.core.db import Review, ReviewLabel
from src.core.llm import LLMClient, llm_client
from src.core.logging import get_logger
from src.core.rate_limit import LLMBudgetExceeded
from src.core.taxonomy import GENERIC_THEME, OTHER_THEME, Taxonomy, taxonomy
from src.weekly_loop.clusterer import Label, ReviewClusterer

log = get_logger(__name__)

PROMPT_VERSION = "review_theme.v1"  # shared with the clusterer on purpose
THRESHOLDS_PATH = Path(__file__).resolve().parents[2] / "config" / "pattern_thresholds.yaml"

Classification = Literal[
    "recurring", "rising", "one-off", "insufficient_data", "not_applicable", "unavailable"
]
SessionFactory = Callable[[], Any]  # async_sessionmaker: ``async with factory() as session``


class Thresholds(BaseModel):
    version: int = 1
    window_days: int = Field(default=7, ge=1)
    history_weeks: int = Field(default=4, ge=2, le=12)
    recurring_min_count: int = Field(default=3, ge=1)
    rising_min_count: int = Field(default=5, ge=1)
    rising_ratio: float = Field(default=1.5, gt=1.0)
    rising_min_prior_weeks: int = Field(default=2, ge=1)
    max_stale_days: int = Field(default=14, ge=0)
    not_applicable_themes: list[str] = Field(default_factory=lambda: [OTHER_THEME, GENERIC_THEME])


def load_thresholds(path: Path = THRESHOLDS_PATH) -> Thresholds:
    with open(path, encoding="utf-8") as f:
        return Thresholds.model_validate(yaml.safe_load(f))


@dataclass(frozen=True)
class PatternResult:
    classification: Classification
    cluster_key: str | None = None
    label_source: str | None = None  # prefilter | model
    label_valid: bool = True  # False: the model named no taxonomy label, so it became other:general
    count: int | None = None  # c0: reviews with this key in the latest week
    comparison: tuple[int | None, ...] = ()  # c1..c3, None for a week with no history
    baseline: float | None = None  # mean of the prior weeks that exist
    prior_weeks: int = 0
    window_start: date | None = None
    window_end: date | None = None  # the data horizon
    data_through: date | None = None
    stale_days: int | None = None
    taxonomy_version: int | None = None
    reason: str | None = None  # why insufficient_data, not_applicable or unavailable
    freshness: str | None = None
    tokens_used: int = 0
    elapsed_ms: int = 0

    @property
    def counted(self) -> bool:
        """True when the classification rests on review counts (the Composer may quote them)."""
        return self.classification in {"recurring", "rising", "one-off"}

    def summary(self) -> dict[str, Any]:
        """A PII-free dict for the trace and the routing note."""
        return {
            "classification": self.classification,
            "cluster_key": self.cluster_key,
            "count": self.count,
            "comparison": list(self.comparison),
            "window": [d.isoformat() if d else None for d in (self.window_start, self.window_end)],
            "data_through": self.data_through.isoformat() if self.data_through else None,
            "stale_days": self.stale_days,
            "reason": self.reason,
        }


def classify(c0: int, prior: list[int], t: Thresholds) -> Literal["rising", "recurring", "one-off"]:
    """The §8.5 rules for a key with enough history. *prior* holds the weeks that exist (c1..c3)."""
    if len(prior) >= t.rising_min_prior_weeks and c0 >= t.rising_min_count:
        baseline = sum(prior) / len(prior)
        if c0 >= t.rising_ratio * baseline:
            return "rising"
    if c0 >= t.recurring_min_count:
        return "recurring"
    return "one-off"


class PatternAgent:
    def __init__(
        self,
        session_factory: SessionFactory,
        llm: LLMClient | None = None,
        *,
        tax: Taxonomy | None = None,
        thresholds: Thresholds | None = None,
        clock: Clock = system_clock,
        timeout_seconds: float | None = None,
        max_completion_tokens: int | None = None,
    ) -> None:
        self._sessions = session_factory
        self._llm = llm or llm_client
        self._tax = tax or taxonomy
        self._t = thresholds or load_thresholds()
        self._clock = clock
        self._timeout = timeout_seconds or settings.pattern_timeout_seconds
        self._max_tokens = max_completion_tokens or settings.cluster_max_completion_tokens
        self._vocabulary = ReviewClusterer(self._llm, self._tax, clock=clock)

    # ── Public API ─────────────────────────────────────────────────────────────

    async def run(self, question: str) -> PatternResult:
        """Classify the redacted *question*. Never raises (cancellation excepted)."""
        started = time.monotonic()

        def ms() -> int:
            return int((time.monotonic() - started) * 1000)

        try:
            result = await asyncio.wait_for(self._classify(question), self._timeout)
        except TimeoutError:
            result = PatternResult("unavailable", reason="timeout")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the database and the model raise their own types
            log.warning("pattern_agent_error", category="response_loop", error=type(exc).__name__)
            result = PatternResult("unavailable", reason=f"error:{type(exc).__name__}")
        result = PatternResult(**{**result.__dict__, "elapsed_ms": ms()})
        log.info(
            "pattern_agent",
            category="response_loop",
            agent="pattern",
            classification=result.classification,
            cluster_key=result.cluster_key,  # a taxonomy label, not the question
            count=result.count,
            stale_days=result.stale_days,
            reason=result.reason,
            tokens=result.tokens_used,
            elapsed_ms=result.elapsed_ms,
        )
        return result

    # ── Internals ──────────────────────────────────────────────────────────────

    async def _classify(self, question: str) -> PatternResult:
        if not question or not question.strip():  # intake rejects these; defence in depth
            return PatternResult("not_applicable", reason="empty_question")

        label, valid, tokens, failure = await self._label(question)
        if failure is not None:
            return PatternResult("unavailable", reason=failure, tokens_used=tokens)

        key = label.cluster_key
        base: dict[str, Any] = {
            "cluster_key": key,
            "label_source": label.source,
            "label_valid": valid,
            "tokens_used": tokens,
            "taxonomy_version": self._tax.version,
        }
        if label.theme_id in self._t.not_applicable_themes:
            return PatternResult("not_applicable", reason="catch_all", **base)

        async with self._sessions() as session:
            return await self._count(session, label, base)

    async def _label(self, question: str) -> tuple[Label, bool, int, str | None]:
        """(label, was_valid, tokens, failure reason). A failure means no usable label."""
        if not self._vocabulary.needs_model(question):  # short and names nothing: no model call
            return Label(GENERIC_THEME, "general", "prefilter"), True, 0, None
        if self._llm.provider_name == "mock":
            return Label(OTHER_THEME, "general", "none"), True, 0, "no_llm_provider"
        try:
            response = await self._llm.generate(
                self._vocabulary.single_prompt(question),
                system_prompt=self._vocabulary.system_prompt,
                temperature=0.0,
                max_tokens=self._max_tokens,
            )
        except LLMBudgetExceeded as exc:
            return Label(OTHER_THEME, "general", "none"), True, 0, f"llm_budget:{exc.kind}"
        tokens = response.prompt_tokens + response.completion_tokens
        if (
            response.finish_reason == "length"
        ):  # cut off (a reasoning model can spend it all): never parsed
            return Label(OTHER_THEME, "general", "none"), True, tokens, "truncated"
        found, _ = self._vocabulary.parse_labels(response.text or "", 1)
        if 1 not in found:
            return Label(OTHER_THEME, "general", "none"), True, tokens, "unparseable"
        label, valid = self._vocabulary.resolve_label(found[1])
        if not valid:
            log.warning("pattern_label_invalid", category="response_loop")
        return label, valid, tokens, None

    async def _count(
        self, session: AsyncSession, label: Label, base: dict[str, Any]
    ) -> PatternResult:
        t, version = self._t, self._tax.version
        in_version = ReviewLabel.taxonomy_version == version

        horizon = await session.scalar(
            select(func.max(Review.review_date))
            .join(ReviewLabel, ReviewLabel.synthetic_review_id == Review.synthetic_review_id)
            .where(in_version)
        )
        if horizon is None:  # nothing labelled under this taxonomy version (edge-case 3.9)
            return PatternResult("insufficient_data", reason="no_labelled_reviews", **base)
        earliest = await session.scalar(
            select(func.min(Review.review_date))
            .join(ReviewLabel, ReviewLabel.synthetic_review_id == Review.synthetic_review_id)
            .where(in_version)
        )

        today = to_ist(self._clock.now()).date()
        stale = max(0, (today - horizon).days)
        span = t.window_days
        weeks = [
            (horizon - timedelta(days=span * (k + 1) - 1), horizon - timedelta(days=span * k))
            for k in range(t.history_weeks)
        ]  # (start, end) of c0, c1, c2, c3
        common = {
            "data_through": horizon,
            "stale_days": stale,
            "window_start": weeks[0][0],
            "window_end": weeks[0][1],
            "freshness": (
                f"Counts are as fresh as the last weekly run: reviews through {horizon:%d %b %Y}, "
                f"{stale} day{'s' if stale != 1 else ''} ago."
            ),
        }
        if stale > t.max_stale_days:
            return PatternResult("insufficient_data", reason="stale_data", **base, **common)

        oldest = weeks[-1][0]
        totals = await self._daily(session, in_version, oldest, horizon)
        keyed = await self._daily(
            session,
            in_version,
            oldest,
            horizon,
            ReviewLabel.theme_id == label.theme_id,
            ReviewLabel.subtopic == label.subtopic,
        )

        def weekly(daily: dict[date, int], start: date, end: date) -> int:
            return sum(n for d, n in daily.items() if start <= d <= end)

        exists = [
            start >= earliest and weekly(totals, start, end) > 0 for start, end in weeks
        ]  # a partial week or one with no reviews at all is a missing week, not a zero
        counts = [weekly(keyed, s, e) if exists[i] else None for i, (s, e) in enumerate(weeks)]
        prior = [c for c in counts[1:] if c is not None]
        shown = {
            "count": counts[0],
            "comparison": tuple(counts[1:]),
            "prior_weeks": len(prior),
            "baseline": (sum(prior) / len(prior)) if prior else None,
        }
        if not exists[0] or not prior:  # under 2 weeks of classified history
            return PatternResult(
                "insufficient_data", reason="short_history", **base, **common, **shown
            )
        return PatternResult(classify(counts[0] or 0, prior, t), **base, **common, **shown)

    @staticmethod
    async def _daily(
        session: AsyncSession, in_version: Any, start: date, end: date, *extra: Any
    ) -> dict[date, int]:
        rows = await session.execute(
            select(Review.review_date, func.count())
            .join(ReviewLabel, ReviewLabel.synthetic_review_id == Review.synthetic_review_id)
            .where(in_version, Review.review_date >= start, Review.review_date <= end, *extra)
            .group_by(Review.review_date)
        )
        return {d: n for d, n in rows.all()}
