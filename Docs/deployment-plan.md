# Deployment Plan

Backend on **Render** (native Python web service with a persistent disk, no Docker). Frontend on **Vercel** (Next.js). The schedule is **GitHub Actions** calling the backend. Decisions behind this are in `architecture.md` §11.5 and ADR-12; the scheduler is plan task 5.11.

```
 Browser ──► Vercel (Next.js, server-side proxy /api/*) ──Bearer API_TOKEN──► Render (FastAPI, SQLite + Chroma on /data)
                                                                                 ▲
 GitHub Actions cron (Mon 08:00 / 09:00 IST) ──Bearer API_TOKEN, trigger + poll──┘        Render ──► Workspace MCP server ──► Docs / Gmail
```

Nothing here is deployed yet. Every step below is to do; the "Verify" lines say how to know it worked.

---

## 1. Before you start

| Need | Detail |
|---|---|
| Accounts | Render (paid plan: a disk and always-on are required), Vercel, GitHub (repo admin, to add secrets). |
| Repo | Pushed to GitHub with `main` as the deploy branch. Both Render and Vercel deploy from it. |
| Secrets to generate | `API_TOKEN` (long random string, 32+ chars), `HASH_SECRET` (long random, **never changes once set**), `SESSION_SECRET` (32+ random chars). Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| Keys you already have | An LLM key (Groq/OpenAI-compatible `OPENAI_API_KEY`, or `GEMINI_API_KEY`), the Workspace MCP server URL, the Google Doc id, the Gmail draft recipient. |
| Decision | Region: one close to the users (for example Singapore). Put Render and, if you can, Vercel functions in the same region. |

`HASH_SECRET` keys the review dedup hash. Changing it makes every review look new and the next run backfills. Production refuses the development default.

---

## 2. Backend on Render

### 2.1 Create the service

**Fastest way:** the repository has a blueprint, `render.yaml`, with every setting in this section (build and start commands, health check, the 5 GB disk at `/data`, one instance, the non-secret environment variables). Render dashboard → **New → Blueprint** → connect the repo → fill in the variables it asks for (the ones marked secret in 2.3). The table below is the same thing by hand, and says why each value is what it is.

Render dashboard → **New → Web Service** → connect the repo.

| Setting | Value |
|---|---|
| Runtime | Python 3 (native, not Docker) |
| Branch | `main` |
| Instance type | **A paid plan with at least 2 GB RAM.** The BGE model is about 440 MB and loads in memory; a free instance sleeps, has no disk and is too small. Measure after the first deploy and resize if needed. |
| Instances | **1.** SQLite and the in-process run lock assume a single instance. Do not turn on autoscaling. |
| Build command | `pip install -r requirements.lock && python scripts/prefetch_model.py` |
| Start command | `sh scripts/start.sh` |
| Health check path | `/healthz` |
| Auto-deploy | **Off** (see 5. Deploy rules), or on with a deploy filter you control. |

`prefetch_model.py` downloads the pinned BGE revision into the project folder at build time and fails the build if the revision or size differs. `start.sh` creates the data directories (database, Chroma, usage ledger), runs `alembic upgrade head`, then serves one `uvicorn` worker on `$PORT`.

### 2.2 Persistent disk

Add a **Disk** to the service: mount path `/data`, size 5 GB to start (the SQLite file and the Chroma directory are small; ingestion of ten source pages is well under 1 GB). One disk attaches to one service, which is why the weekly run executes inside this web service and not in a separate Render cron job.

### 2.3 Environment variables

Set these in the service's Environment tab. Mark every key and secret as a secret.

| Variable | Value | Notes |
|---|---|---|
| `PYTHON_VERSION` | `3.12.x` | Matches `requirements.lock`. |
| `APP_ENV` | `production` | Turns on the production checks. |
| `DATABASE_URL` | `sqlite+aiosqlite:////data/groww_loop.db` | Four slashes: an absolute path on the disk. |
| `CHROMA_PERSIST_DIR` | `/data/chroma_db` | |
| `LLM_USAGE_FILE` | `/data/llm_usage.json` | So the rate-limit ledger survives deploys. |
| `EMBEDDING_CACHE_DIR` | `./.model_cache` | Same folder `prefetch_model.py` filled at build. Do **not** point it at `/data`. |
| `EMBEDDING_LOCAL_FILES_ONLY` | `true` | Never download the model on a request. |
| `REQUIRE_MODEL_READY` | `true` | `/healthz` answers 503 until the model has loaded, so Render routes no traffic early. |
| `API_TOKEN` | generated | The operator token. The same value goes to Vercel and to the GitHub secrets. |
| `HASH_SECRET` | generated | Set once, never rotate. |
| `LLM_PROVIDER` | `openai` (or `gemini`) | See `.env.example`. |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_LLM_MODEL` | your Groq values | Or `GEMINI_API_KEY` for Gemini. |
| `MCP_SERVER_URL` | `https://<mcp-service>.onrender.com/mcp/sse` | Empty means weekly runs end `partially_published` (nothing reaches Google). |
| `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_TO` | yours | |

Other settings keep their defaults. `.env.example` lists them all.

### 2.4 Verify the backend

1. The deploy log ends with `embedding_model_loaded` then `model_ready`.
2. `curl https://<service>.onrender.com/healthz` → `{"status":"ok","model":"ready"}` (it is a 503 `starting` for a few seconds first).
3. `curl -H "Authorization: Bearer $API_TOKEN" https://<service>.onrender.com/api/sources` → 11 sources, `freshness: "unknown"` (nothing ingested yet).
4. The same call with a wrong token → 401.

### 2.5 First data load

The corpus is empty on a new disk. Run ingestion once (section 4, step 4) before testing questions. Reviews for the weekly pulse backfill on the first weekly run; that first run is a preview (section 4, step 5) so nothing is published.

---

## 3. Frontend on Vercel

### 3.1 Create the project

Vercel → **Add New → Project** → import the same repo.

| Setting | Value |
|---|---|
| Framework preset | Next.js (auto-detected) |
| Root directory | **`frontend`** |
| Build / output | defaults (`next build`) |
| Node version | 20 or 22 |
| Production branch | `main` |

### 3.2 Environment variables (Production)

All server-side. **None may start with `NEXT_PUBLIC_`**; a test fails if a client file reads them.

| Variable | Value |
|---|---|
| `BACKEND_URL` | `https://<service>.onrender.com` (no trailing slash) |
| `API_TOKEN` | the same value as on Render |
| `SESSION_SECRET` | generated, 32+ characters |
| `FRONTEND_USERS` | **Demo: leave it unset.** The sign-in page then shows a built-in login (user `demo`, password `demo1234`, one admin who can do everything). Setting it to a JSON list of users with scrypt hashes turns the demo login off. |

**Demo deployment:** skip `FRONTEND_USERS`. The login is public on the sign-in page, so anyone with the URL can approve and retire; use a throwaway deployment, or set real users (below) before sharing the link widely. For real users, build `FRONTEND_USERS` locally and paste it as one line:

```
node frontend/scripts/hash-password.mjs "the password"
```

```
[{"id":"agent1","name":"Support Agent","role":"support_agent","hash":"scrypt$..."},
 {"id":"pm1","name":"Product Manager","role":"product_manager","hash":"scrypt$..."},
 {"id":"admin1","name":"Admin","role":"admin","hash":"scrypt$..."}]
```

Roles and what each may do are in `frontend/lib/access.ts`. Use real, distinct passwords.

### 3.3 Preview deployments

Vercel builds every branch. A preview points at whatever `BACKEND_URL` it is given, which is the production backend. **Do not give previews the production `API_TOKEN` or `FRONTEND_USERS`.** Leave those variables Production-only in Vercel, so previews build but cannot sign in or call the backend.

### 3.4 Verify the frontend

1. Open the Vercel URL → redirected to the sign-in page.
2. Sign in (demo: `demo` / `demo1234`) → Home shows the queue count and the open-signals count (not an error banner).
3. Submit a fee question on Home → it appears in the Queue with a draft (needs the corpus from 2.5).
4. Browser dev tools → Network: only `/api/*` calls on the Vercel origin; no request goes to Render directly; no token in any request or response.
5. Cookies: `gl_session` is `HttpOnly` and `Secure` (Secure is set when `NODE_ENV` is production, which Vercel sets).

---

## 4. Scheduler on GitHub Actions

The workflows only keep time. They call the backend and poll the run (`scripts/ci/trigger_and_wait.py`), so the weekly loop reads the same database the response loop writes.

1. Repo → Settings → Secrets and variables → Actions → add **secrets** `BACKEND_URL` (the Render URL) and `API_TOKEN` (the same token).
2. The workflows need no other secret: the LLM, MCP and Google settings live on Render.
3. Actions tab → confirm the three workflows are enabled: Weekly ingestion (Mon 08:00 IST), Weekly pulse (Mon 09:00, 12:00, 15:00 IST), Republish pulse (manual).
4. **Dispatch "Weekly ingestion" once.** Verify: green job; step summary shows a run with `succeeded`; `GET /api/sources` now shows dates and `fresh`; a question from 3.4 gets a cited draft.
5. **Dispatch "Weekly pulse" with trigger `manual`** (a preview: claims no review, publishes nothing). Verify: green job; a Preview pulse in the interface's Weekly Pulse screen.
6. When the preview looks right, dispatch with `catch_up` once to publish the first real week (or wait for Monday's scheduled run). Verify: a Published pulse, the Google Doc has the new section, a Gmail draft exists.

Exit codes of the job: green = done or nothing to do; red = failed, missed, or abandoned by a deploy; the weekly job is also red for `blocked` and `partially_published` (use Republish for the latter).

---

## 5. Deploy rules

- **Do not deploy on Mondays between 08:00 and 10:00 IST.** A deploy restarts the instance and abandons a run in progress. The lock goes stale after 2 hours and the 12:00 IST catch-up hit reruns the week, but avoiding it is cleaner.
- **Backend first.** The two sides deploy independently. For a breaking API change, ship the backend with the old response shape kept for one release, then the frontend, then remove the old shape.
- **Migrations run on start** (`alembic upgrade head` in `start.sh`). A migration must be backwards compatible with the previous frontend. Take a disk snapshot before a deploy that adds a migration.
- **Never change** `HASH_SECRET`, `EMBEDDING_MODEL`, `EMBEDDING_MODEL_REVISION` or `EMBEDDING_DIMENSIONS` on a live disk. A model change means re-embedding into a fresh collection (arch ADR-11).

---

## 6. Backups

The database and the Chroma store now live only on the Render disk. The GitHub cache and artifact copies no longer exist.

- Enable **Render disk snapshots** (daily) and note the retention of your plan.
- Before any risky change, take a manual snapshot.
- If the disk is lost: restore the latest snapshot. Starting empty would backfill ten weeks of reviews and append a **duplicate pulse** to the Google Doc; do not run the weekly workflow on an empty disk. Re-run ingestion, then check the Doc by hand before any publish.
- The Google Doc and Gmail drafts are the published record and are not affected by a disk loss.

---

## 7. Operating it

| Question | Where |
|---|---|
| Is it up and ready? | `GET /healthz` (200 `ready`). Set a Render health alert and an uptime monitor on it. |
| Did the weekly run happen? | GitHub Actions run history (red on failure) and the interface's Weekly Pulse run log. |
| What went wrong? | Render logs: structured, counts and ids only, never review or question text. The run row's summary and the interface alert banner name the failing step. |
| A week was missed | Dispatch Weekly pulse with `catch_up`. |
| A pulse is partially published | Dispatch Republish pulse with its id. Tick "docs confirmed absent" only after checking the Doc. |
| Rotate `API_TOKEN` | Change it on Render, Vercel and the GitHub secret together, then redeploy Vercel. Brief downtime for sign-ins until all three match. |
| Add or remove a user | Edit `FRONTEND_USERS` in Vercel and redeploy. |

---

## 8. Known limits

- **One instance, one disk.** No horizontal scaling. The exit is Postgres on Render plus a hosted vector store (arch §11.4).
- **Shared operator token.** Until task 3.17, the backend sees every action as the operator token; the frontend is the real authentication layer. Anyone with `API_TOKEN` is an operator, so keep it to Render, Vercel and GitHub.
- **Cold start.** After a restart the model takes seconds to load; the workflows wait up to about five minutes for `/healthz`.
- **Workspace MCP server** is a separate Render service. If it is on a free plan it sleeps; the first connection can take about a minute (`MCP_CONNECT_TIMEOUT_SECONDS` is 90 for this).
- **Refine** is not built (task 3.11); the interface shows the 501 message.
- **Not yet verified on real services.** The Render build, the disk mount, the GitHub-to-Render calls and the Vercel proxy have been tested locally and with mocks only. Treat the first deploy as the test, in this order: backend, ingestion, frontend, weekly preview, first publish.

---

## 9. Go-live checklist

- [ ] Secrets generated and stored (`API_TOKEN`, `HASH_SECRET`, `SESSION_SECRET`)
- [ ] Render service created, disk mounted at `/data`, env vars set, deploy green
- [ ] `/healthz` 200 `ready`; `/api/sources` 401 without a token, 200 with
- [ ] Render disk snapshots on
- [ ] Vercel project (root `frontend`), Production env vars set, deploy green
- [ ] Sign-in works for each role; no token or secret visible in the browser
- [ ] GitHub secrets `BACKEND_URL` and `API_TOKEN` set
- [ ] Ingestion dispatched once: green, sources show `fresh`
- [ ] A test question gets a cited draft in the Queue; approve and reject both work
- [ ] Weekly pulse dispatched as `manual`: Preview pulse appears
- [ ] First real week published (`catch_up` or Monday): Doc updated, Gmail draft exists
- [ ] Monday 08:00 and 09:00 IST runs confirmed the following week
