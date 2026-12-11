# Frontend (Next.js)

The interface for the Groww Support & Product Intelligence Loop (plan Phase 5). Design source: `../design/stitch`.

```
cd frontend
cp .env.example .env.local       # fill BACKEND_URL, API_TOKEN, SESSION_SECRET, FRONTEND_USERS
node scripts/hash-password.mjs "the password"     # paste the output into FRONTEND_USERS
npm install
npm run dev                      # http://localhost:3000 (the backend must be running at BACKEND_URL)
npm test && npm run typecheck && npm run build
```

* The browser only talks to this app. `/api/*` is proxied by `app/api/[...path]/route.ts`, which checks the session, the CSRF token and the role, then adds `API_TOKEN` on the server. No credential has a `NEXT_PUBLIC_` name and no client component reads one.
* Roles: `support_agent` (act on drafts), `product_manager` (run a preview), `admin` (everything, and retire an explainer). The backend still has one operator token, so these rules live in `lib/access.ts` until task 3.17.
* Deploy: Vercel, root directory `frontend`, with the four variables from `.env.example` set as server-side environment variables.
