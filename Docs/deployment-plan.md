# Deployment Plan

Backend on **Railway** (Python service with a volume, no Docker). Frontend on **Vercel** (Next.js). The schedule is **GitHub Actions** calling the backend. Decisions behind this are in `architecture.md` §11.5 and ADR-12; the scheduler is plan task 5.11.

```
 Browser ──► Vercel (Next.js, server-side proxy /api/*) ──Bearer API_TOKEN──► Railway (FastAPI, SQLite + Chroma on the /data volume)
                                                                                 ▲
 GitHub Actions cron (Mon 08:00 / 09:00 IST) ──Bearer API_TOKEN, trigger + poll──┘        Railway ──► Workspace MCP server ──► Docs / Gmail
```

Nothing here is deployed yet. Every step below is to do; the "Verify" lines say how to know it worked. The repository holds the build and start settings (`railway.toml`, `requirements.txt`, `.python-version`); the volume, variables and domain are set in the Railway dashboard.

---

## 1. Before you start

| Need | Detail |
|---|---|
| Accounts | Railway (a paid plan: a volume and an always-on service are required; check Railway's current plans and pricing), Vercel, GitHub (repo admin, to add secrets). |
| Repo | Pushed to GitHub with `main` as the deploy branch. Both Railway and Vercel deploy from it. |
| Secrets to generate | `API_TOKEN` (the operator token the interface and the schedule use), `HASH_SECRET` (keys the review dedup hash, **never changes once set**), `SESSION_SECRET` (signs the login cookie, 32+ characters). Generate each with `python -c "import secrets; print(secrets.token_urlsafe(48))"`, and use a different value for each. |
| Keys you already have | An LLM key (Groq/OpenAI-compatible `OPENAI_API_KEY`, and `GEMINI_API_KEY` if the pulse uses Gemini), the Workspace MCP server URL, the Google Doc id, the Gmail draft recipient. |

| Secret | Set on | Purpose | If missing |
|---|---|---|---|
| `API_TOKEN` | Railway, Vercel and the GitHub secrets (the same value) | Bearer token between the services | The backend refuses every request (503). |
| `HASH_SECRET` | Railway | Keys the review dedup hash | Production refuses to start with the development default. |
| `SESSION_SECRET` | Vercel | Signs the session cookie and CSRF token | The interface cannot sign anyone in. |

Changing `HASH_SECRET` makes every review look new, and the next run backfills. Rotating `SESSION_SECRET` only signs everyone out.

---

## 2. Backend on Railway

### 2.1 Create the service

Railway → **New Project → Deploy from GitHub repo** → pick the repository.

| Setting | Value |
|---|---|
| Builder | Railway's default Python builder. It installs `requirements.txt`, an exact copy of the pinned `requirements.lock` (the builder copies only that file before installing, so it cannot point at another file). A test fails if the two differ; after regenerating the lock, run `cp requirements.lock requirements.txt`. |
| Python | `3.12` (the newest 3.12 patch), from `.python-version`. The lockfile is built for 3.12; 3.14 has no wheels for some dependencies. An exact patch such as `3.12.8` can fail to install (see 2.7). |
| Build | `python scripts/prefetch_model.py` (`railway.toml`). Downloads the pinned BGE revision into the project folder and fails the build if the revision or size differs. |
| Start | `sh scripts/start.sh` (`railway.toml`). Creates the data directories, runs `alembic upgrade head`, then serves one `uvicorn` worker on `$PORT`. |
| Health check | `/healthz`, timeout 300 s (`railway.toml`). It answers 503 until the embedding model has loaded. |
| Replicas | **1.** SQLite and the in-process run lock assume a single instance. A service with a volume cannot have more than one anyway. |
| App Sleeping | **Off.** A sleeping backend would miss the Monday runs. |
| Memory | At least **2 GB** for the BGE model (about 700 MB in use). Check the service's usage after the first deploy and adjust. |

### 2.2 Volume

Service → **Settings → Volumes → Add volume**, mount path **`/data`**. The SQLite file, the Chroma directory and the LLM usage ledger live there. A volume is mounted at run time, not during the build, which is why the model is downloaded into the project folder and not onto the volume.

If the service logs `Permission denied` writing to `/data`, add the variable `RAILWAY_RUN_UID=0` so the app runs as the volume's owner.

### 2.3 Variables

Service → **Variables**. Paste each value on its own, with no quotes and no trailing space or newline (the app strips whitespace, but a clean value avoids surprises). Mark keys and secrets as sealed if you do not need to read them back.

| Variable | Value | Notes |
|---|---|---|
| `APP_ENV` | `production` | Turns on the production checks. |
| `DATABASE_URL` | `sqlite+aiosqlite:////data/groww_loop.db` | Four slashes: an absolute path on the volume. |
| `CHROMA_PERSIST_DIR` | `/data/chroma_db` | |
| `LLM_USAGE_FILE` | `/data/llm_usage.json` | So the rate-limit ledger survives deploys. |
| `EMBEDDING_CACHE_DIR` | `./.model_cache` | The folder `prefetch_model.py` filled at build. Do **not** point it at `/data`. |
| `EMBEDDING_LOCAL_FILES_ONLY` | `true` | Never download the model on a request. |
| `REQUIRE_MODEL_READY` | `true` | `/healthz` answers 503 until the model has loaded, so no traffic arrives early. |
| `API_TOKEN` | generated | The operator token. The same value goes to Vercel and the GitHub secrets. |
| `HASH_SECRET` | generated | Set once, never rotate. |
| `LLM_PROVIDER` | `openai` (or `gemini`) | See `.env.example`. |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_LLM_MODEL` | your Groq values | `https://api.groq.com/openai/v1` and `openai/gpt-oss-120b` by default. |
| `PULSE_LLM_PROVIDER`, `PULSE_LLM_MODEL`, `GEMINI_API_KEY` | `gemini`, `gemini-3.6-flash`, your key | Only if the weekly pulse uses its own model. Leave all three out to share the main one. |
| `MCP_SERVER_URL` | `https://<mcp-server>/mcp/sse` | Empty means weekly runs end `partially_published` (nothing reaches Google). |
| `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_TO` | yours | |

`PORT` is set by Railway. Other settings keep their defaults; `.env.example` lists them all.

### 2.4 Public domain

Service → **Settings → Networking → Generate Domain**. The result, `https://<name>.up.railway.app`, is the **`BACKEND_URL`** for Vercel and GitHub (no trailing slash).

### 2.5 Verify the backend

1. The deploy log ends with `embedding_model_loaded` then `model_ready`, and the deployment turns active.
2. `curl https://<backend>/healthz` → `{"status":"ok","model":"ready"}`.
3. `curl -H "Authorization: Bearer $API_TOKEN" https://<backend>/api/sources` → 11 sources, `freshness: "unknown"` (nothing ingested yet).
4. The same call with a wrong token → 401.

### 2.6 First data load

The corpus is empty on a new volume. Run ingestion once (section 4, step 4) before testing questions. Reviews for the weekly pulse backfill on the first weekly run; that first run is a preview (section 4, step 5) so nothing is published.

### 2.7 If the first deploy fails

| Symptom | Likely cause |
|---|---|
| The build fails installing packages, wheels `cp314` | The builder is using Python 3.14. Check `.python-version` is on `main` and set the variable `RAILPACK_PYTHON_VERSION=3.12` (or `NIXPACKS_PYTHON_VERSION`, depending on the builder shown in the build log). |
| The build fails at `mise install` with `No GitHub artifact attestations found for python@…` | The installer cannot verify that exact Python build. Keep `.python-version` at `3.12`, or add the variable `MISE_PYTHON_GITHUB_ATTESTATIONS=false`. |
| `unable to open database file` | `DATABASE_URL` is unset or points outside the volume, or no volume is mounted at `/data`. |
| `Permission denied` on `/data` | Add `RAILWAY_RUN_UID=0` (section 2.2). |
| The health check times out | The model is still loading, or the start failed; read the deploy log. A first start can take a minute or two. |
| `validation error for Settings` | A variable has a bad value (for example a pasted newline in a boolean). Retype it. |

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
| `BACKEND_URL` | the Railway domain from 2.4 (no trailing slash) |
| `API_TOKEN` | the same value as on Railway |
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
3. Submit a fee question on Home → it appears in the Queue with a draft (needs the corpus from 2.6).
4. Browser dev tools → Network: only `/api/*` calls on the Vercel origin; no request goes to Railway directly; no token in any request or response.
5. Cookies: `gl_session` is `HttpOnly` and `Secure` (Secure is set when `NODE_ENV` is production, which Vercel sets).

---

## 4. Scheduler on GitHub Actions

The workflows only keep time. They call the backend and poll the run (`scripts/ci/trigger_and_wait.py`), so the weekly loop reads the same database the response loop writes.

1. Repo → Settings → Secrets and variables → Actions → add **secrets** `BACKEND_URL` (the Railway domain) and `API_TOKEN` (the same token).
2. The workflows need no other secret: the LLM, MCP and Google settings live on Railway.
3. Actions tab → confirm the three workflows are enabled: Weekly ingestion (Mon 08:00 IST), Weekly pulse (Mon 09:00, 12:00, 15:00 IST), Republish pulse (manual).
4. **Dispatch "Weekly ingestion" once.** Verify: green job; step summary shows a run with `succeeded`; `GET /api/sources` now shows dates and `fresh`; a question from 3.4 gets a cited draft.
5. **Dispatch "Weekly pulse" with trigger `manual`** (a preview: claims no review, publishes nothing). Verify: green job; a Preview pulse in the interface's Weekly Pulse screen.
6. When the preview looks right, dispatch with `catch_up` once to publish the first real week (or wait for Monday's scheduled run). Verify: a Published pulse, the Google Doc has the new section, a Gmail draft exists.

Exit codes of the job: green = done or nothing to do; red = failed, missed, or abandoned by a deploy; the weekly job is also red for `blocked` and `partially_published` (use Republish for the latter).

---

## 5. Deploy rules

- **Do not deploy on Mondays between 08:00 and 10:00 IST.** A deploy restarts the instance (with a volume there is a short gap while the new one starts) and abandons a run in progress. The lock goes stale after 2 hours and the 12:00 IST catch-up hit reruns the week, but avoiding it is cleaner.
- **Backend first.** The two sides deploy independently. For a breaking API change, ship the backend with the old response shape kept for one release, then the frontend, then remove the old shape.
- **Migrations run on start** (`alembic upgrade head` in `start.sh`). A migration must be backwards compatible with the previous frontend. Take a backup before a deploy that adds a migration.
- **Never change** `HASH_SECRET`, `EMBEDDING_MODEL`, `EMBEDDING_MODEL_REVISION` or `EMBEDDING_DIMENSIONS` on a live volume. A model change means re-embedding into a fresh collection (arch ADR-11).

---

## 6. Backups

The database and the Chroma store live only on the Railway volume. The GitHub cache and artifact copies no longer exist.

- Use Railway's volume backups if your plan offers them, and note the retention. If it does not, export the SQLite file and the Chroma directory now and then (for example with the Railway CLI).
- Before any risky change, take a manual backup.
- If the volume is lost: restore the latest backup. Starting empty would backfill ten weeks of reviews and append a **duplicate pulse** to the Google Doc; do not run the weekly workflow on an empty volume. Re-run ingestion, then check the Doc by hand before any publish.
- The Google Doc and Gmail drafts are the published record and are not affected by a volume loss.

---

## 7. Operating it

| Question | Where |
|---|---|
| Is it up and ready? | `GET /healthz` (200 `ready`). Add an uptime monitor on it. |
| Did the weekly run happen? | GitHub Actions run history (red on failure) and the interface's Weekly Pulse run log. |
| What went wrong? | Railway deploy and service logs: structured, counts and ids only, never review or question text. The run row's summary and the interface alert banner name the failing step. |
| A week was missed | Dispatch Weekly pulse with `catch_up`. |
| A pulse is partially published | Dispatch Republish pulse with its id, or use "Create email draft" on the pulse screen if only the Gmail step is missing. Tick "docs confirmed absent" only after checking the Doc. |
| Rotate `API_TOKEN` | Change it on Railway, Vercel and the GitHub secret together, then redeploy Vercel. Brief downtime for sign-ins until all three match. |
| Add or remove a user | Edit `FRONTEND_USERS` in Vercel and redeploy. |

---

## 8. Known limits

- **One instance, one volume.** No horizontal scaling. The exit is Postgres on Railway plus a hosted vector store (arch §11.4).
- **Shared operator token.** Until task 3.17, the backend sees every action as the operator token; the frontend is the real authentication layer. Anyone with `API_TOKEN` is an operator, so keep it to Railway, Vercel and GitHub.
- **Cold start.** After a restart the model takes seconds to load; the workflows wait up to about five minutes for `/healthz`.
- **Workspace MCP server** is a separate service. If it sleeps when idle, the first connection can take about a minute (`MCP_CONNECT_TIMEOUT_SECONDS` is 90 for this).
- **Refine** is not built (task 3.11); the interface shows the 501 message.
- **Not yet verified on real services.** The Railway build, the volume mount, the GitHub-to-Railway calls and the Vercel proxy have been tested locally and with mocks only. Treat the first deploy as the test, in this order: backend, ingestion, frontend, weekly preview, first publish.

---

## 9. Go-live checklist

- [ ] Secrets generated and stored (`API_TOKEN`, `HASH_SECRET`, `SESSION_SECRET`)
- [ ] Railway service created, volume mounted at `/data`, variables set, deploy active
- [ ] Domain generated; `/healthz` 200 `ready`; `/api/sources` 401 without a token, 200 with
- [ ] Volume backups on, or an export routine chosen
- [ ] Vercel project (root `frontend`), Production variables set, deploy green
- [ ] Sign-in works for each role; no token or secret visible in the browser
- [ ] GitHub secrets `BACKEND_URL` and `API_TOKEN` set
- [ ] Ingestion dispatched once: green, sources show `fresh`
- [ ] A test question gets a cited draft in the Queue; approve and reject both work
- [ ] Weekly pulse dispatched as `manual`: Preview pulse appears
- [ ] First real week published (`catch_up` or Monday): Doc updated, Gmail draft exists
- [ ] Monday 08:00 and 09:00 IST runs confirmed the following week
