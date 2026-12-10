"""Response-loop API (task 3.16): questions, queue, drafts, actions, Idempotency-Key, auth."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.db import ActionLog, IdempotencyKey, Question
from src.interface.api import create_app
from src.response_loop.approval import ApprovalGate
from src.response_loop.controller import Controller, ReviewResult
from src.response_loop.runtime import QuestionProcessor
from tests.unit.test_approval_gate import GOOD, seed
from tests.unit.test_controller import ANSWERED, FACTS_DOWN, Stub, pattern
from tests.unit.test_controller_flow import OutScan, Rev
from tests.unit.test_response_store import Composer

TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Refiner:
    async def refine(self, session, question_id, draft, feedback, round_):
        from src.response_loop.store import create_draft_version

        return await create_draft_version(
            session, question_id, origin="refinement", expected_parent=draft.draft_id,
            fields=dict(reply_text=draft.reply_text, draft_type=draft.draft_type, refinement_round=round_, approval_status="pending"),
        )  # fmt: skip


def make(db_session, *, facts=ANSWERED, token=TOKEN, refiner=None, controller=None):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    ctl = controller or Controller(
        Stub(facts), Stub(pattern()), OutScan(), composer=Composer(), reviewer=Rev(ReviewResult("pass")),
        agent_timeout_seconds=1.0, dispatch_budget_seconds=2.0,
    )  # fmt: skip
    processor = QuestionProcessor(ctl, factory)
    app = create_app(
        session_factory=factory,
        token=token,
        processor=processor,
        gate=ApprovalGate(refiner=refiner),
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return app, http


async def ask(http, app, text="What is the exit load of HDFC Mid Cap?", headers=None, **body):
    r = await http.post(
        "/api/questions", json={"question": text, **body}, headers={**AUTH, **(headers or {})}
    )
    await app.state.wait_idle()
    return r


# ── Auth ──────────────────────────────────────────────────────────────────────

ENDPOINTS = [
    ("post", "/api/questions", {"question": "x"}),
    ("get", "/api/questions/q1", None),
    ("get", "/api/queue", None),
    ("get", "/api/drafts/d1", None),
    ("post", "/api/drafts/d1/approve", {"version": 1}),
    ("post", "/api/drafts/d1/edit", {"version": 1, "text": "x"}),
    ("post", "/api/drafts/d1/reject", {"version": 1}),
    ("post", "/api/drafts/d1/refine", {"version": 1, "feedback": "x"}),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
async def test_every_endpoint_needs_the_token(db_session, method, path, body):
    app, http = make(db_session)
    async with http:
        r = await http.request(method, path, json=body)
        bad = await http.request(method, path, json=body, headers={"Authorization": "Bearer wrong"})
    assert (r.status_code, bad.status_code) == (401, 401)


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS[:3])
async def test_an_unset_token_fails_closed(db_session, method, path, body):
    app, http = make(db_session, token="")
    async with http:
        assert (await http.request(method, path, json=body, headers=AUTH)).status_code == 503


# ── Questions ─────────────────────────────────────────────────────────────────


async def test_a_question_is_accepted_at_once_then_processed_in_the_background(db_session):
    app, http = make(db_session)
    async with http:
        r = await http.post(
            "/api/questions",
            json={"question": "What is the exit load of HDFC Mid Cap?", "session_id": "s-1"},
            headers=AUTH,
        )
        assert r.status_code == 202 and r.json()["status"] == "pending"
        qid = r.json()["question_id"]
        await app.state.wait_idle()
        status = (await http.get(f"/api/questions/{qid}", headers=AUTH)).json()
    assert (
        status["status"] == "drafted"
        and status["current_version"] == 1
        and status["current_draft_id"]
    )
    assert status["cluster_key"] == "fees_charges:exit_load"
    assert (await db_session.get(Question, qid)).session_id == "s-1"


async def test_pii_is_redacted_before_anything_is_stored_or_returned(db_session):
    app, http = make(db_session)
    async with http:
        r = await ask(http, app, "My phone is 9876543210, what is the exit load of HDFC Mid Cap?")
        qid = r.json()["question_id"]
        draft_id = (await http.get(f"/api/questions/{qid}", headers=AUTH)).json()[
            "current_draft_id"
        ]
        view = (await http.get(f"/api/drafts/{draft_id}", headers=AUTH)).json()
    assert r.json()["pii_redaction_count"] == 1
    assert "9876543210" not in r.text and "9876543210" not in str(view)
    assert "REDACTED" in view["question"]["text"]


@pytest.mark.parametrize(
    ("text", "code"), [("", "empty"), ("   ", "empty"), ("x" * 2500, "too_long")]
)
async def test_a_rejected_question_is_a_422_that_never_echoes_the_input(db_session, text, code):
    app, http = make(db_session)
    async with http:
        r = await ask(http, app, text)
    assert (
        r.status_code == 422
        and r.json()["error"] == code
        and text.strip()[:20] not in r.text
        or not text.strip()
    )
    assert (await db_session.execute(select(func.count()).select_from(Question))).scalar_one() == 0


async def test_a_failed_run_ends_with_a_person_not_a_stuck_question(db_session):
    class Boom:
        async def process(self, question):
            raise RuntimeError("boom")

    app, http = make(db_session, controller=Boom())
    async with http:
        qid = (await ask(http, app)).json()["question_id"]
        status = (await http.get(f"/api/questions/{qid}", headers=AUTH)).json()
    assert status["status"] == "needs_human" and status["current_draft_id"] is None


async def test_unknown_question_and_draft_are_404(db_session):
    app, http = make(db_session)
    async with http:
        assert (await http.get("/api/questions/nope", headers=AUTH)).status_code == 404
        assert (await http.get("/api/drafts/nope", headers=AUTH)).status_code == 404
        r = await http.post("/api/drafts/nope/approve", json={"version": 1}, headers=AUTH)
    assert (r.status_code, r.json()["error"]) == (404, "draft_not_found")


# ── Queue and draft view ──────────────────────────────────────────────────────


async def test_the_queue_lists_drafted_and_needs_human_with_the_current_draft(db_session):
    app, http = make(db_session)
    app2, http2 = make(db_session, facts=FACTS_DOWN)
    async with http, http2:
        await ask(http, app, "exit load one")
        await ask(http2, app2, "exit load two")
        items = (await http.get("/api/queue", headers=AUTH)).json()
        humans = (await http.get("/api/queue?status=needs_human", headers=AUTH)).json()
        limited = (await http.get("/api/queue?limit=1", headers=AUTH)).json()
    assert items["count"] == 2 and {i["status"] for i in items["items"]} == {
        "drafted",
        "needs_human",
    }
    assert [i["draft_type"] for i in humans["items"]] == ["needs_human"]
    assert limited["count"] == 1
    drafted = next(i for i in items["items"] if i["status"] == "drafted")
    assert (drafted["version"], drafted["priority"], drafted["reviewer_status"]) == (
        1,
        "P2",
        "pass",
    )


@pytest.mark.parametrize("query", ["status=bogus", "status=", "limit=0", "limit=1000"])
async def test_a_bad_queue_query_is_a_422(db_session, query):
    app, http = make(db_session)
    async with http:
        assert (await http.get(f"/api/queue?{query}", headers=AUTH)).status_code == 422


async def test_the_draft_view_has_the_lineage_and_the_actions(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        await http.post(
            f"/api/drafts/{d.draft_id}/edit",
            json={"version": 1, "text": GOOD.replace("1%", "1.0%")},
            headers=AUTH,
        )
        view = (await http.get(f"/api/drafts/{d.draft_id}", headers=AUTH)).json()
    assert [(h["version"], h["is_current"], h["approval_status"]) for h in view["lineage"]] == [
        (1, False, "edited"),
        (2, True, "pending"),
    ]
    assert [(a["action"], a["actor"]) for a in view["actions"]] == [("edit", "api-token")]
    assert view["draft"]["reply_text"] == GOOD and view["draft"]["citation_snapshot"]["chunks"]
    assert "agent_trace" not in view  # arrives with task 3.14


# ── Actions ───────────────────────────────────────────────────────────────────


async def test_approve_over_http_binds_to_the_text_and_closes_the_question(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        r = await http.post(f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers=AUTH)
    body = r.json()
    assert r.status_code == 200 and body["action"] == "approve"
    assert (
        body["draft"]["approval_status"] == "approved"
        and body["draft"]["approved_by"] == "api-token"
    )
    assert len(body["draft"]["approved_text_hash"]) == 64
    assert (await db_session.get(Question, qid)).status == "closed"


async def test_a_second_approve_is_409_without_a_key_and_the_same_200_with_one(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    key = {"Idempotency-Key": "k-approve-1"}
    async with http:
        first = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers={**AUTH, **key}
        )
        again = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers={**AUTH, **key}
        )
        bare = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers=AUTH
        )
    assert first.status_code == 200 and again.status_code == 200 and again.json() == first.json()
    assert again.headers["idempotent-replay"] == "true" and "idempotent-replay" not in first.headers
    assert (bare.status_code, bare.json()["error"]) == (409, "already_actioned")
    n = (
        await db_session.execute(
            select(func.count()).select_from(ActionLog).where(ActionLog.action == "approve")
        )
    ).scalar_one()
    assert n == 1


async def test_a_stale_version_and_a_replaced_draft_are_409(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        wrong = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 5}, headers=AUTH
        )
        await http.post(
            f"/api/drafts/{d.draft_id}/edit", json={"version": 1, "text": GOOD}, headers=AUTH
        )
        old = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers=AUTH
        )
    assert (wrong.status_code, wrong.json()["error"]) == (409, "stale_version")
    assert (old.status_code, old.json()["error"]) == (409, "stale_version")


async def test_a_failing_edit_is_200_with_failures_and_then_cannot_be_approved(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        r = await http.post(
            f"/api/drafts/{d.draft_id}/edit",
            json={"version": 1, "text": "Fine. You should stay invested."},
            headers=AUTH,
        )
        new_id = r.json()["draft"]["draft_id"]
        approve = await http.post(
            f"/api/drafts/{new_id}/approve", json={"version": 2}, headers=AUTH
        )
    assert (
        r.status_code == 200
        and "bad_citation" in r.json()["failures"]
        and r.json()["draft"]["reviewer_status"] == "hard_fail"
    )
    assert (approve.status_code, approve.json()["error"]) == (422, "unsendable")


async def test_reject_and_its_reason_code(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        bad = await http.post(
            f"/api/drafts/{d.draft_id}/reject",
            json={"version": 1, "reason_code": "meh"},
            headers=AUTH,
        )
        ok = await http.post(
            f"/api/drafts/{d.draft_id}/reject",
            json={"version": 1, "reason_code": "wrong_answer"},
            headers=AUTH,
        )
    assert (bad.status_code, bad.json()["error"]) == (422, "invalid")
    assert ok.status_code == 200 and ok.json()["draft"]["approval_status"] == "rejected"


async def test_refine_is_501_until_the_refinement_logic_exists_and_works_with_it(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    app2, http2 = make(db_session, refiner=Refiner())
    async with http, http2:
        none = await http.post(
            f"/api/drafts/{d.draft_id}/refine",
            json={"version": 1, "feedback": "shorter"},
            headers=AUTH,
        )
        done = await http2.post(
            f"/api/drafts/{d.draft_id}/refine",
            json={"version": 1, "feedback": "shorter"},
            headers=AUTH,
        )
    assert (none.status_code, none.json()["error"]) == (501, "refinement_unavailable")
    assert done.status_code == 200 and done.json()["draft"]["origin"] == "refinement"


async def test_the_sixth_refine_is_refused(db_session):
    qid, d = await seed(db_session, refinement_round=5)
    app, http = make(db_session, refiner=Refiner())
    async with http:
        r = await http.post(
            f"/api/drafts/{d.draft_id}/refine",
            json={"version": 1, "feedback": "again"},
            headers=AUTH,
        )
    assert (r.status_code, r.json()["error"]) == (422, "cap_reached")


@pytest.mark.parametrize(
    ("verb", "body"),
    [
        ("approve", {}),
        ("approve", {"version": 0}),
        ("edit", {"version": 1}),
        ("refine", {"version": 1, "feedback": "x" * 2001}),
    ],
)
async def test_a_malformed_body_is_a_422(db_session, verb, body):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    async with http:
        r = await http.post(f"/api/drafts/{d.draft_id}/{verb}", json=body, headers=AUTH)
    assert r.status_code == 422


# ── Idempotency ───────────────────────────────────────────────────────────────


async def test_the_same_key_and_body_asks_one_question_and_replays(db_session):
    app, http = make(db_session)
    key = {"Idempotency-Key": "k-q-1"}
    async with http:
        a = await ask(http, app, headers=key)
        b = await ask(http, app, headers=key)
    assert a.status_code == b.status_code == 202 and a.json() == b.json()
    assert b.headers["idempotent-replay"] == "true"
    assert (await db_session.execute(select(func.count()).select_from(Question))).scalar_one() == 1


async def test_a_new_key_or_no_key_is_a_new_question(db_session):
    app, http = make(db_session)
    async with http:
        ids = {
            (await ask(http, app, headers={"Idempotency-Key": f"k-{n}"})).json()["question_id"]
            for n in range(2)
        }
        ids.add((await ask(http, app)).json()["question_id"])
    assert len(ids) == 3


async def test_the_same_key_with_a_different_body_is_refused(db_session):
    app, http = make(db_session)
    key = {"Idempotency-Key": "k-reuse"}
    async with http:
        await ask(http, app, "first question", headers=key)
        r = await ask(http, app, "a different question", headers=key)
    assert (r.status_code, r.json()["error"]) == (422, "idempotency_key_reuse")
    assert (await db_session.execute(select(func.count()).select_from(Question))).scalar_one() == 1


async def test_a_rejected_question_is_replayed_too(db_session):
    app, http = make(db_session)
    key = {"Idempotency-Key": "k-empty"}
    async with http:
        a = await ask(http, app, "", headers=key)
        b = await ask(http, app, "", headers=key)
    assert a.status_code == b.status_code == 422 and b.headers["idempotent-replay"] == "true"


@pytest.mark.parametrize("bad", ["", "   ", "k" * 129])
async def test_an_invalid_key_is_a_422(db_session, bad):
    app, http = make(db_session)
    async with http:
        r = await ask(http, app, headers={"Idempotency-Key": bad})
    assert r.status_code == 422 and r.json()["error"] == "invalid_idempotency_key"


async def test_the_same_key_on_another_endpoint_does_not_collide(db_session):
    qid, d = await seed(db_session)
    app, http = make(db_session)
    key = {"Idempotency-Key": "shared"}
    async with http:
        q = await ask(http, app, headers=key)
        r = await http.post(
            f"/api/drafts/{d.draft_id}/approve", json={"version": 1}, headers={**AUTH, **key}
        )
    assert q.status_code == 202 and r.status_code == 200
    n = (await db_session.execute(select(func.count()).select_from(IdempotencyKey))).scalar_one()
    assert n == 2


async def test_a_request_that_crashes_releases_its_key(db_session):
    from src.interface.idempotency import run_idempotent

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def boom():
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        await run_idempotent(factory, "s POST /p", "k1", "h", boom)

    async def ok():
        return 200, {"ok": True}

    assert await run_idempotent(factory, "s POST /p", "k1", "h", ok) == (200, {"ok": True}, False)


async def test_a_key_still_running_is_409(db_session):
    from datetime import UTC, datetime

    from src.interface.idempotency import run_idempotent

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    db_session.add(
        IdempotencyKey(
            scope="s POST /p",
            key="k2",
            request_hash="h",
            state="started",
            created_at=datetime.now(UTC),
        )
    )
    await db_session.commit()

    async def never():
        raise AssertionError("must not run")

    status, body, replayed = await run_idempotent(factory, "s POST /p", "k2", "h", never)
    assert (status, body["error"], replayed) == (409, "in_progress", False)
