"""
approval.py — the human approval gate, backend (plan task 3.15, arch §6, ADR-10, edge-cases 3.20 and 5.2).

    gate = ApprovalGate()
    await gate.approve(session, question_id, version=2, actor="user-7")
    await gate.edit(session, question_id, version=2, actor="user-7", text="...")   # a new version
    await gate.reject(session, question_id, version=3, actor="user-7", reason_code="wrong_answer")
    await gate.refine(session, question_id, version=3, actor="user-7", feedback="shorter")

Rules the gate enforces (a person is the last net, so it is never a bypass):

* **Every action names the current version.** A different version, or one already actioned, is refused with
  ``GateError`` (HTTP 409) and changes nothing: a double click or a second browser tab cannot approve twice.
  The approval itself is one conditional ``UPDATE`` (``pending`` -> ``approved``), so two racing requests
  cannot both win. **One approval is one reply**: the question closes with it.
* **A person's edit is not a bypass.** It becomes a new ``human_edit`` version (the old one is kept, marked
  ``edited``) and every code-level check runs on it again (the Reviewer's: sentence cap, one allowed citation
  with the right last-checked date, PII, advice and returns patterns). A version that fails is saved with its
  failures and **cannot be approved** (``unsendable``). Approval re-runs the code checks as well, and refuses a
  flagged draft or one with no reply text.
* **Approval binds to the text.** It stores who, when and ``approved_text_hash`` (SHA-256 of the exact reply),
  so what the system wrote and what was sent stay separate in the trail. Each action is logged with the actor.
* **Refine** is counted per question (at most 5 rounds, the 6th is refused, edge-case 3.17). Acting on the
  feedback is the refinement logic of task 3.11, supplied as ``refiner``; without one the request is refused
  rather than silently ignored. Feedback text is not stored (only its length), since it is free text.

Only redacted text, statuses and counts are stored or logged.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Protocol

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import canonical_store
from src.core.db import Draft, Question
from src.core.logging import get_logger
from src.response_loop.controller import MAX_REFINEMENTS, refinement_allowed
from src.response_loop.reviewer import Reviewer
from src.response_loop.store import (
    StaleDraft,
    add_action,
    create_draft_version,
    current_draft,
    draft_history,
    get_question,
)

log = get_logger(__name__)

MAX_EDIT_CHARS = 2000
REJECT_REASONS = ("wrong_answer", "not_needed", "needs_escalation", "other")
EDITABLE_TYPES = (
    "answer",
    "canonical_answer",
    "refusal",
    "performance_redirect",
    "clarify",
    "not_covered",
)
OPEN_QUESTION_STATUSES = ("drafted", "needs_human")
UNSENDABLE_STATUSES = ("flagged", "hard_fail")


class GateError(Exception):
    """An action the gate refused. ``code`` is stable for the API (task 3.16); nothing was changed."""

    STATUS = {
        "not_found": 404,
        "stale_version": 409,
        "already_actioned": 409,
        "unsendable": 422,
        "explainer_retired": 409,
        "no_reply": 422,
        "invalid": 422,
        "cap_reached": 422,
        "refinement_unavailable": 501,
    }

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail

    @property
    def status_code(self) -> int:
        return self.STATUS[self.code]


class Refiner(Protocol):
    """Task 3.11: re-run the affected component and create the next draft version."""

    async def refine(
        self, session: AsyncSession, question_id: str, draft: Draft, feedback: str, round_: int
    ) -> Draft: ...


@dataclass(frozen=True)
class GateResult:
    draft: Draft
    action: str  # approve | edit | reject | refine
    failures: tuple[
        str, ...
    ] = ()  # code-check failures of an edited version (empty when it passed)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


class ApprovalGate:
    def __init__(self, checker: Reviewer | None = None, refiner: Refiner | None = None) -> None:
        self._checker = checker or Reviewer()  # code checks only: no chunk source, no model
        self._refiner = refiner

    # ── Public actions ─────────────────────────────────────────────────────────

    async def approve(
        self, session: AsyncSession, question_id: str, *, version: int, actor: str,
        now: datetime | None = None,
    ) -> GateResult:  # fmt: skip
        """Approve the named current version. Refused when it is stale, actioned, flagged, failed or empty."""
        draft = await self._open_draft(session, question_id, version, actor)
        if not draft.reply_text.strip():
            raise GateError(
                "no_reply", "this draft has no reply text; edit it or close the question"
            )
        if draft.reviewer_status in UNSENDABLE_STATUSES:
            raise GateError("unsendable", f"reviewer status is {draft.reviewer_status}")
        failures = self._checker.code_checks(self._as_review_input(draft))
        if failures:  # the text changed since the Reviewer saw it, or a check was never run on it
            raise GateError("unsendable", ",".join(failures))
        when = now or _now()
        won = await session.execute(
            update(Draft)
            .where(
                Draft.draft_id == draft.draft_id,
                Draft.is_current.is_(True),
                Draft.approval_status == "pending",
            )
            .values(
                approval_status="approved",
                approved_by=actor,
                approved_at=when,
                approved_text_hash=text_hash(draft.reply_text),
            )
        )
        if won.rowcount != 1:  # type: ignore[attr-defined]  # another request approved or edited first
            await session.rollback()
            raise GateError("already_actioned")
        reused = await self._count_reuse(
            session, draft
        )  # may refuse: a retired explainer cannot be sent
        await add_action(
            session, question_id, "approve", actor, draft_id=draft.draft_id,
            detail=f"version={draft.version}" + (" canonical_reuse" if reused else ""),
            round_=draft.refinement_round, now=when, commit=False,
        )  # fmt: skip
        await self._close(session, question_id)
        await session.commit()
        await session.refresh(draft)
        log.info(
            "draft_approved",
            category="response_loop",
            question_id=question_id,
            version=draft.version,
        )
        return GateResult(draft, "approve")

    async def edit(
        self, session: AsyncSession, question_id: str, *, version: int, actor: str, text: str,
        draft_type: str | None = None, now: datetime | None = None,
    ) -> GateResult:  # fmt: skip
        """Save a person's edit as a new version and run every code check on it. A failing edit is kept, unsendable."""
        draft = await self._open_draft(session, question_id, version, actor)
        text = (text or "").strip()
        if not text:
            raise GateError("invalid", "the edited reply is empty")
        if len(text) > MAX_EDIT_CHARS:
            raise GateError("invalid", f"the edited reply is over {MAX_EDIT_CHARS} characters")
        new_type = draft_type or (draft.draft_type if draft.draft_type != "needs_human" else None)
        if new_type not in EDITABLE_TYPES:
            raise GateError("invalid", "choose a draft type for the reply")
        when = now or _now()
        review_fields = self._review_fields(draft)
        dropped = await self._retired_canonical(session, draft)
        if (
            dropped
        ):  # the person is writing their own reply: it no longer rests on the retired explainer
            review_fields = self._without_canonical(review_fields)
        candidate = SimpleNamespace(**{**review_fields, "reply_text": text, "draft_type": new_type})
        failures = self._checker.code_checks(candidate)
        fields = self._copy_fields(draft) | {
            "reply_text": text,
            "draft_type": new_type,
            "composer_source": "human",
            "reviewer_status": "hard_fail" if failures else "pass",
            "reviewer_flags": ",".join(failures) or None,
            "incomplete_checks": None,
            "approval_status": "pending",
        }
        if dropped:
            fields |= {
                "canonical_explainer_id": None,
                "citation_snapshot": json.dumps(review_fields["snapshot"], sort_keys=True)
                if review_fields["snapshot"]
                else None,
            }
        try:
            new = await create_draft_version(
                session, question_id, origin="human_edit", fields=fields,
                expected_parent=draft.draft_id, commit=False,
            )  # fmt: skip
        except StaleDraft as exc:
            await session.rollback()
            raise GateError("stale_version") from exc
        draft.approval_status = (
            "edited"  # superseded by the person's version; the row is otherwise untouched
        )
        await add_action(
            session, question_id, "edit", actor, draft_id=new.draft_id,
            detail=f"from_version={draft.version}"
            + (" canonical_dropped" if dropped else "")
            + (f" failed={','.join(failures)}" if failures else ""),
            round_=draft.refinement_round, now=when, commit=False,
        )  # fmt: skip
        await session.commit()
        log.info(
            "draft_edited",
            category="response_loop",
            question_id=question_id,
            version=new.version,
            failures=list(failures),
        )
        return GateResult(new, "edit", failures)

    async def reject(
        self, session: AsyncSession, question_id: str, *, version: int, actor: str,
        reason_code: str = "other", now: datetime | None = None,
    ) -> GateResult:  # fmt: skip
        """Reject the named current version and close the question (nothing is sent)."""
        if reason_code not in REJECT_REASONS:
            raise GateError("invalid", f"reason_code must be one of {', '.join(REJECT_REASONS)}")
        draft = await self._open_draft(session, question_id, version, actor)
        won = await session.execute(
            update(Draft)
            .where(
                Draft.draft_id == draft.draft_id,
                Draft.is_current.is_(True),
                Draft.approval_status == "pending",
            )
            .values(approval_status="rejected")
        )
        if won.rowcount != 1:  # type: ignore[attr-defined]
            await session.rollback()
            raise GateError("already_actioned")
        await add_action(
            session, question_id, "reject", actor, draft_id=draft.draft_id,
            detail=f"reason={reason_code}", round_=draft.refinement_round, now=now, commit=False,
        )  # fmt: skip
        await self._close(session, question_id)
        await session.commit()
        await session.refresh(draft)
        return GateResult(draft, "reject")

    async def refine(
        self, session: AsyncSession, question_id: str, *, version: int, actor: str, feedback: str,
        now: datetime | None = None,
    ) -> GateResult:  # fmt: skip
        """Ask for another round on the named version. At most 5 rounds per question; the 6th is refused."""
        draft = await self._open_draft(session, question_id, version, actor)
        feedback = (feedback or "").strip()
        if not feedback:
            raise GateError("invalid", "say what to change")
        history = await draft_history(session, question_id)
        round_ = max(d.refinement_round for d in history) + 1
        if not refinement_allowed(round_):
            raise GateError(
                "cap_reached",
                f"{MAX_REFINEMENTS} refinement rounds are used; edit the reply by hand or escalate",
            )
        if self._refiner is None:
            raise GateError("refinement_unavailable", "refinement is not available yet (task 3.11)")
        new = await self._refiner.refine(session, question_id, draft, feedback, round_)
        await add_action(
            session, question_id, "refine", actor, draft_id=new.draft_id,
            detail=f"feedback_chars={len(feedback)}", round_=round_, now=now,
        )  # fmt: skip
        return GateResult(new, "refine")

    # ── Internals ──────────────────────────────────────────────────────────────

    async def _open_draft(
        self, session: AsyncSession, question_id: str, version: int, actor: str
    ) -> Draft:
        """The current draft if *version* names it and it is still waiting; otherwise the right refusal."""
        if not (actor or "").strip():
            raise GateError("invalid", "an actor is required")
        question = await get_question(session, question_id)
        if question is None:
            raise GateError("not_found")
        draft = await current_draft(session, question_id)
        if draft is None:
            raise GateError("not_found", "the question has no draft")
        if question.status not in OPEN_QUESTION_STATUSES or draft.approval_status != "pending":
            raise GateError("already_actioned")
        if draft.version != version:
            raise GateError("stale_version", f"the current version is {draft.version}")
        return draft

    @staticmethod
    async def _retired_canonical(session: AsyncSession, draft: Draft) -> bool:
        """True when the draft rests on an explainer that has been retired (or no longer exists)."""
        if not draft.canonical_explainer_id:
            return False
        row = await canonical_store.get(session, draft.canonical_explainer_id)
        return row is None or not canonical_store.is_active(row)

    @staticmethod
    def _without_canonical(fields: dict[str, Any]) -> dict[str, Any]:
        """Review fields of a draft that no longer reuses its explainer: one link, the first, as a plain answer."""
        snapshot = dict(fields.get("snapshot") or {})
        for key in ("source_links", "canonical_explainer_id"):
            snapshot.pop(key, None)
        return {**fields, "canonical_explainer_id": None, "snapshot": snapshot or None}

    async def _count_reuse(self, session: AsyncSession, draft: Draft) -> bool:
        """After the approval UPDATE, inside its transaction (task 4.8): refuse a retired explainer, else count.

        The check runs after the UPDATE so the write lock is held and a retire cannot slip in before the commit.
        A draft a person edited is not counted as a reuse of the explainer: they wrote the words that were sent.
        Returns whether a reuse was counted.
        """
        if not draft.canonical_explainer_id:
            return False
        if await self._retired_canonical(session, draft):
            await session.rollback()
            raise GateError(
                "explainer_retired",
                "the canonical explainer this draft reuses has been retired: edit the reply or refine it",
            )
        if draft.origin == "human_edit":
            return False
        await canonical_store.increment_reuse(session, draft.canonical_explainer_id)
        return True

    @staticmethod
    async def _close(session: AsyncSession, question_id: str) -> None:
        await session.execute(
            update(Question).where(Question.question_id == question_id).values(status="closed")
        )

    @staticmethod
    def _review_fields(draft: Draft) -> dict[str, Any]:
        return {
            "reply_text": draft.reply_text,
            "draft_type": draft.draft_type,
            "citation_url": draft.citation_url,
            "snapshot": json.loads(draft.citation_snapshot) if draft.citation_snapshot else None,
            "last_checked": draft.last_checked,
            "canonical_explainer_id": draft.canonical_explainer_id,
            "model_written": False,
        }

    def _as_review_input(self, draft: Draft) -> SimpleNamespace:
        return SimpleNamespace(**self._review_fields(draft))

    @staticmethod
    def _copy_fields(draft: Draft) -> dict[str, Any]:
        """What a new version inherits from the one it replaces."""
        keep = (
            "citation_url", "last_checked", "citation_snapshot", "canonical_explainer_id", "routing_team",
            "routing_priority", "routing_reason", "facts_status", "pattern_classification", "rework_count",
            "refinement_round",
        )  # fmt: skip
        return {k: getattr(draft, k) for k in keep}
