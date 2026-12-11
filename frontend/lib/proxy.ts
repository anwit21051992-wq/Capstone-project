// The server-side proxy: the only code that holds the backend credential (arch §10.3, §11.5).
import { roleMayCall } from "./access";
import { CSRF_COOKIE, SESSION_COOKIE, csrfValid, readSession } from "./session";

export interface ProxyEnv {
  backendUrl: string;
  apiToken: string;
  sessionSecret: string;
  fetchImpl?: typeof fetch;
}

const STATE_CHANGING = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const PASS_HEADERS = ["content-type", "idempotency-key", "accept"];

function cookieValue(header: string | null, name: string): string | undefined {
  for (const part of (header ?? "").split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) return rest.join("=");
  }
  return undefined;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

export async function proxyRequest(req: Request, path: string, env: ProxyEnv): Promise<Response> {
  const cookie = cookieValue(req.headers.get("cookie"), SESSION_COOKIE);
  const session = await readSession(cookie, env.sessionSecret);
  if (!session || !cookie) return json(401, { error: "unauthorized" });

  const method = req.method.toUpperCase();
  if (STATE_CHANGING.has(method)) {
    if (!(await csrfValid(cookie, req.headers.get("x-csrf-token"), env.sessionSecret))) {
      return json(403, { error: "csrf_failed" });
    }
  }
  if (!roleMayCall(session.role, method, path)) return json(403, { error: "forbidden" });

  const url = new URL(req.url);
  const target = `${env.backendUrl.replace(/\/$/, "")}/api/${path}${url.search}`;
  const headers = new Headers({ authorization: `Bearer ${env.apiToken}`, "x-actor": session.id });
  for (const name of PASS_HEADERS) {
    const value = req.headers.get(name);
    if (value) headers.set(name, value);
  }
  const body = STATE_CHANGING.has(method) ? await req.text() : undefined;
  let upstream: Response;
  try {
    upstream = await (env.fetchImpl ?? fetch)(target, { method, headers, body: body || undefined, cache: "no-store" });
  } catch {
    return json(502, { error: "backend_unreachable" });
  }
  const out = new Headers({ "content-type": upstream.headers.get("content-type") ?? "application/json" });
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { CSRF_COOKIE };
