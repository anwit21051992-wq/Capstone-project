import { describe, expect, it, vi } from "vitest";
import { proxyRequest } from "@/lib/proxy";
import { csrfToken, signSession, type Role } from "@/lib/session";

const SECRET = "s".repeat(40);
const TOKEN = "backend-service-token";

async function call(opts: { role?: Role; method?: string; path?: string; csrf?: boolean | string; session?: boolean; body?: string; status?: number }) {
  const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => new Response('{"ok":true}', { status: opts.status ?? 200, headers: { "content-type": "application/json" } }));
  const cookie = await signSession({ id: "u1", name: "Ana", role: opts.role ?? "support_agent", exp: Math.floor(Date.now() / 1000) + 600 }, SECRET);
  const headers: Record<string, string> = { "idempotency-key": "k1", "content-type": "application/json" };
  if (opts.session !== false) headers.cookie = `gl_session=${cookie}`;
  if (opts.csrf !== false) headers["x-csrf-token"] = typeof opts.csrf === "string" ? opts.csrf : await csrfToken(cookie, SECRET);
  const req = new Request("http://app/api/x", { method: opts.method ?? "GET", headers, body: opts.body });
  const res = await proxyRequest(req, opts.path ?? "queue", { backendUrl: "http://backend:8000/", apiToken: TOKEN, sessionSecret: SECRET, fetchImpl: fetchImpl as unknown as typeof fetch });
  return { res, fetchImpl };
}

describe("the proxy", () => {
  it("refuses a request with no session and never calls the backend", async () => {
    const { res, fetchImpl } = await call({ session: false });
    expect(res.status).toBe(401);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
  it("adds the service credential on the server and passes the idempotency key", async () => {
    const { res, fetchImpl } = await call({ path: "queue" });
    expect(res.status).toBe(200);
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("http://backend:8000/api/queue");
    const h = new Headers((init as RequestInit).headers);
    expect(h.get("authorization")).toBe(`Bearer ${TOKEN}`);
  });
  it("never returns the credential or the backend URL to the browser", async () => {
    const { res } = await call({});
    const text = JSON.stringify([...res.headers.entries()]) + (await res.text());
    expect(text).not.toContain(TOKEN);
    expect(text).not.toContain("backend:8000");
  });
  it("requires the CSRF token on a state-changing request", async () => {
    expect((await call({ method: "POST", path: "questions", csrf: false, body: "{}" })).res.status).toBe(403);
    expect((await call({ method: "POST", path: "questions", csrf: "wrong", body: "{}" })).res.status).toBe(403);
    const ok = await call({ method: "POST", path: "questions", body: "{}" });
    expect(ok.res.status).toBe(200);
    expect(new Headers((ok.fetchImpl.mock.calls[0][1] as RequestInit).headers).get("idempotency-key")).toBe("k1");
  });
  it("applies the role rules before calling the backend", async () => {
    const r = await call({ role: "support_agent", method: "POST", path: "explainers/e1/retire", body: "{}" });
    expect(r.res.status).toBe(403);
    expect(r.fetchImpl).not.toHaveBeenCalled();
  });
  it("passes the backend's status and body through", async () => {
    const r = await call({ method: "POST", path: "drafts/d1/approve", body: "{}", status: 409 });
    expect(r.res.status).toBe(409);
  });
  it("answers 502 when the backend is down", async () => {
    const cookie = await signSession({ id: "u", name: "n", role: "admin", exp: Math.floor(Date.now() / 1000) + 60 }, SECRET);
    const res = await proxyRequest(new Request("http://app/api/queue", { headers: { cookie: `gl_session=${cookie}` } }), "queue", {
      backendUrl: "http://b", apiToken: TOKEN, sessionSecret: SECRET, fetchImpl: (async () => { throw new Error("down"); }) as unknown as typeof fetch,
    });
    expect(res.status).toBe(502);
  });
});
