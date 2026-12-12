"""POST /api/pulses/{id}/email-draft: one Gmail draft per pulse, never a send."""

from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.core.db import Pulse
from src.interface.api import create_app
from src.mcp_integrations.workspace_mcp import TOOL_GMAIL_DRAFT
from src.weekly_loop.gmail_publisher import GmailPublisher
from tests.unit.test_publishers import FakeClient, drafted, failed
from tests.unit.test_republish import stored

TOKEN = "a-long-random-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def client(db_session, fake, to="team@example.com"):
    app = create_app(
        session_factory=async_sessionmaker(db_session.bind, expire_on_commit=False),
        token=TOKEN,
        gmail=GmailPublisher(fake, recipients=to, subject="Weekly Pulse"),
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


class TestEmailDraft:
    async def test_creates_one_draft_and_records_it(self, db_session):
        await stored(db_session, status="validated", docs_status=None, gmail_status=None)
        fake = FakeClient(drafted("d-9"))
        async with client(db_session, fake) as c:
            r = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
            again = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
        assert r.status_code == 200 and r.json()["created"] is True
        assert r.json()["gmail_draft_id"] == "d-9"
        assert again.json()["created"] is False and again.json()["gmail_draft_id"] == "d-9"
        assert [name for name, _ in fake.calls] == [TOOL_GMAIL_DRAFT]
        await db_session.refresh(await db_session.get(Pulse, "p-1"))
        assert (await db_session.get(Pulse, "p-1")).gmail_draft_id == "d-9"

    async def test_a_preview_gets_a_marked_draft_and_stays_a_preview(self, db_session):
        await stored(
            db_session, status="preview", with_window=False, docs_status=None, gmail_status=None
        )
        fake = FakeClient(drafted("d-2"))
        async with client(db_session, fake) as c:
            r = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
        assert r.status_code == 200 and r.json()["status"] == "preview"
        assert "Preview" in fake.calls[0][1]["subject"]

    async def test_failure_is_reported_and_no_draft_id_is_stored(self, db_session):
        await stored(db_session, status="validated", docs_status=None, gmail_status=None)
        fake = FakeClient(failed(TOOL_GMAIL_DRAFT, "AUTH_ERROR"))
        async with client(db_session, fake) as c:
            r = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
        assert r.status_code == 502 and r.json()["error"] == "draft_failed"
        assert (await db_session.get(Pulse, "p-1")).gmail_draft_id is None

    async def test_no_recipient_and_unknown_pulse_and_auth(self, db_session):
        await stored(db_session, status="validated", docs_status=None, gmail_status=None)
        async with client(db_session, FakeClient(), to="") as c:
            none = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
            missing = await c.post("/api/pulses/nope/email-draft", headers=AUTH)
            anon = await c.post("/api/pulses/p-1/email-draft")
        assert (none.status_code, none.json()["error"]) == (503, "no_recipient")
        assert missing.status_code == 404
        assert anon.status_code == 401

    async def test_completes_a_partial_pulse_whose_docs_step_is_done(self, db_session):
        await stored(db_session, docs_status="published", gmail_status="failed")
        async with client(db_session, FakeClient(drafted("d-3"))) as c:
            r = await c.post("/api/pulses/p-1/email-draft", headers=AUTH)
        assert r.json()["status"] == "published"
