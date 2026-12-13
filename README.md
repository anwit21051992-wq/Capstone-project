# Groww Support & Product Intelligence Loop

> **Facts-only. No investment advice.**

A governed web application that joins two feedback streams for Groww and HDFC Mutual Fund schemes, and lets each one inform the other:

| Loop | Input | Output |
|---|---|---|
| **Response loop** (support) | A customer's fee or scheme question | A cited, compliance-checked **draft reply**. A person approves, edits or rejects it. Nothing is sent without that approval. |
| **Weekly loop** (product) | Public Play Store reviews | A **weekly pulse** of the top themes (counts, quotes, action ideas, week-on-week trend), appended to a Google Doc, with a Gmail draft (never a send). |

The loops are linked. A question asked five times in seven days becomes a **support signal** that appears in the next pulse, and a pulse theme about fees can become a reviewed **fee explainer** that support replies reuse.

## How it works

```
 Public pages (HDFC scheme pages, Groww help and pricing pages)
        │ ingestion: fetch → parse → chunk → embed (BGE, local) → Chroma + SQLite
        ▼
 Question ─► PII redaction ─► Controller ─┬─ Facts agent      (retrieval + cited answer)
                                          ├─ Pattern agent    (rising / recurring / one-off)
                                          └─ Compliance agent (advice, returns, PII)
                                   ▼
                       Composer ─► Reviewer ─► Draft ─► human approval ─► reply

 Play Store reviews ─► cluster into themes ─► pulse (≤ 250 words) ─► validators ─► Google Doc + Gmail draft
```

**Guardrails, in three layers.** Code (PII redaction, return-figure and advice patterns, length limits, a citation-domain allowlist, the approval gate), agents (Compliance in and out, a Reviewer that hard-fails uncited claims) and prompts (facts-only framing and refusals). The Gmail integration can only create drafts: the send tool is blocked in the client.

## What you get

A Next.js interface with sign-in and these screens:

| Screen | Purpose |
|---|---|
| **Home** | Waiting-for-review count, open support signals, and a box to try a question. |
| **Queue** | Incoming questions (redacted) with the draft, citation, routing note, pattern and reviewer flags. Approve, edit or reject. |
| **Weekly Pulse** | The pulse for any stored week: themes, quotes, action ideas, trend, support signals, run log. Run a preview, open the Google Doc, create the email draft. |
| **Sources** | Every source page with its type, last-checked date and freshness. |
| **Explainers** | Canonical fee explainers with their sources and reuse counts. Admins can retire one. |

Locally, with no users configured, the sign-in page offers a demo login: **`demo` / `demo1234`** (one admin).

## Tech stack

- **Backend:** Python 3.12, FastAPI, SQLAlchemy (async) with SQLite, Alembic migrations, ChromaDB.
- **Embeddings:** `BAAI/bge-base-en-v1.5` through FastEmbed, run locally at a pinned revision (no key needed).
- **LLMs:** Gemini or any OpenAI-compatible endpoint (Groq by default), configurable separately for the answers and the pulse.
- **Google Docs and Gmail:** through an MCP server (`MCP_SERVER_URL`).
- **Frontend:** Next.js 15, React 19, Tailwind. It does the sign-in and proxies `/api/*` to the backend, so no token reaches the browser.
- **Scheduler:** GitHub Actions calls the backend, so the work runs where the data lives.

## Repository layout

```
config/            source_registry.yaml (every source URL), theme_taxonomy.yaml, compliance_patterns.yaml
src/
  core/            config, PII redaction, logging, LLM client, embedder, database models
  ingestion/       fetcher, parsers, chunker, embedding
  weekly_loop/     review fetcher, clusterer, pulse generator, publishers, schedule gate
  response_loop/   controller, agents, composer, reviewer, approval gate, signals
  mcp_integrations/  Google Workspace MCP client
  interface/       FastAPI routes (read, response, schedule, explainers, email draft)
frontend/          the Next.js app
migrations/        Alembic (every schema change is one)
scripts/           start.sh, setup_db.py, run_ingestion.py, run_weekly.py, prefetch_model.py, ci/, oracle/ …
tests/             unit and integration tests
design/stitch/     the UI mockups the interface is built from
Docs/              architecture, implementation plan, deployment plans
render.yaml        Render blueprint for the backend
```

## Quick start (local)

**Prerequisites:** Python **3.12** (the lockfile is built for it; 3.14 lacks wheels), Node 20 or 22, and an LLM key (Gemini, or an OpenAI-compatible one such as Groq).

```bash
# 1. Backend environment
python -m venv .venv
.venv\Scripts\activate                # Windows   (macOS/Linux: source .venv/bin/activate)
pip install uv
uv pip install -r requirements.lock
pip install -e . --no-deps

# 2. Settings
copy .env.example .env                # then edit: LLM keys, HASH_SECRET, API_TOKEN, optional MCP and Google settings
python scripts/llm_smoke.py           # checks the LLM answers and the BGE model loads (first run downloads ~210 MB)

# 3. Database and sources
python scripts/setup_db.py            # applies migrations; safe to re-run
python scripts/validate_registry.py
python scripts/run_ingestion.py       # fetches and embeds the 11 source pages

# 4. Run
sh scripts/start.sh                   # migrates, then serves the backend on :8000
```

In a second terminal, the interface:

```bash
cd frontend
copy .env.example .env.local          # BACKEND_URL, API_TOKEN (the same as the backend), SESSION_SECRET (32+ chars)
npm install
npm run dev                           # http://localhost:3000, sign in as demo / demo1234
```

`/healthz` answers 503 `starting` until the embedding model has loaded when `REQUIRE_MODEL_READY=true` (off by default locally).

> **Windows: `DLL load failed while importing _row_cy`.** Smart App Control blocks SQLAlchemy's unsigned compiled extension. `pytest` works around it. For scripts and `alembic`, set `DISABLE_SQLALCHEMY_CEXT_RUNTIME=1` first (PowerShell: `$env:DISABLE_SQLALCHEMY_CEXT_RUNTIME = "1"`).

## Configuration

Everything is an environment variable, listed with comments in `.env.example`. The ones you will touch first:

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_LLM_MODEL` / `GEMINI_API_KEY`, `LLM_MODEL` | The model for questions. |
| `PULSE_LLM_PROVIDER`, `PULSE_LLM_MODEL` | Optional separate model for the weekly pulse. |
| `API_TOKEN` | Operator token between the interface and the backend (the same value on both sides). |
| `HASH_SECRET` | Keys the review dedup hash. **Set once, never change it.** |
| `MCP_SERVER_URL`, `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_TO` | Publishing to Google. Without them a weekly run ends `partially_published`. |
| `DATABASE_URL`, `CHROMA_PERSIST_DIR` | Where the data lives (a persistent disk in production). |

**Adding a source:** add an entry to `config/source_registry.yaml`, run `python scripts/validate_registry.py`, then run an ingestion. No code change.

**Schema changes** are always Alembic migrations, never `create_all`:

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```

After changing dependencies in `pyproject.toml`, regenerate the lock (CI fails if it is stale):

```bash
uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 -o requirements.lock
```

## Tests and checks

```bash
pytest                                       # the full backend suite is slow (over 10 minutes); run a folder or file while developing
ruff check . && ruff format --check .
python scripts/pii_audit.py                  # exit 1 if any store or log holds raw PII
cd frontend && npm run typecheck && npm test
```

## Deployment

The backend is a single Python process with SQLite and Chroma on a persistent disk, so it runs on **one instance**. The frontend goes on Vercel and GitHub Actions keeps the schedule (Monday ingestion, then the weekly pulse with catch-up runs).

| Document | What it covers |
|---|---|
| [`Docs/deployment-plan.md`](Docs/deployment-plan.md) | Render (backend, `render.yaml`), Vercel (frontend), GitHub Actions secrets, deploy rules, backups, go-live checklist. |
| [`Docs/oracle-vm-deployment.md`](Docs/oracle-vm-deployment.md) | The same backend on any Ubuntu VM with one script (`scripts/oracle/setup.sh`). |

Nothing here has been deployed to a real host from this repository yet; treat the first deploy as the test.

## Documentation

- [`Docs/problemStatement.md`](Docs/problemStatement.md): what the project is for.
- [`Docs/architecture.md`](Docs/architecture.md): components, data model, pipelines, agents, compliance and interface.
- [`Docs/implementation-plan.md`](Docs/implementation-plan.md): every task and its status, with the decisions behind them.
- [`Docs/source-mapping.md`](Docs/source-mapping.md), [`Docs/edge-case.md`](Docs/edge-case.md), [`Docs/eval.md`](Docs/eval.md): sources, edge cases and evaluation.

---

> **Facts-only. No investment advice.**
