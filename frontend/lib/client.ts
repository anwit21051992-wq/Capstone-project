"use client";
// Browser-side calls. They go to this app's own /api (the proxy), carry the CSRF token, and send an
// Idempotency-Key on every state-changing request so a double click or a retry cannot act twice.

export class ClientError extends Error {
  constructor(
    public status: number,
    public code: string,
    public detail?: string,
  ) {
    super(detail ? `${code}: ${detail}` : code);
  }
}

function csrf(): string {
  const m = document.cookie.match(/(?:^|; )gl_csrf=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : "";
}

export async function send<T = unknown>(method: "POST" | "GET", path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { accept: "application/json" };
  if (method === "POST") {
    headers["content-type"] = "application/json";
    headers["x-csrf-token"] = csrf();
    headers["idempotency-key"] = crypto.randomUUID();
  }
  const res = await fetch(`/api/${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const data = (await res.json().catch(() => ({}))) as { error?: string; detail?: string } & T;
  if (!res.ok) throw new ClientError(res.status, data.error ?? "error", data.detail);
  return data;
}

/** A sentence for each stable error code the backend or the proxy can return. */
export function explain(e: unknown): string {
  if (!(e instanceof ClientError)) return "Something went wrong. Try again.";
  const known: Record<string, string> = {
    stale_version: "This draft changed while you were looking at it. Reload to see the latest version.",
    already_actioned: "Someone has already acted on this draft.",
    explainer_retired: "The explainer this reply uses was retired. Edit the reply or refine it.",
    unsendable: "This reply fails a check and cannot be sent.",
    no_reply: "There is no reply text. Edit it or reject the question.",
    cap_reached: "All 5 refinement rounds are used. Edit the reply by hand or escalate.",
    refinement_unavailable: "Refinement is not available yet.",
    run_in_progress: "A weekly run is already in progress.",
    csrf_failed: "Your session needs a refresh. Reload the page and try again.",
    forbidden: "Your role cannot do this.",
    unauthorized: "Your session has ended. Sign in again.",
    backend_unreachable: "The server could not be reached. Try again in a moment.",
    mcp_not_configured: "The Google connection is not set up on the server (MCP_SERVER_URL).",
    no_recipient: "No email recipient is set on the server (GMAIL_DRAFT_TO).",
    draft_failed: "Gmail did not create the draft. Try again, or check the run log.",
    invalid: e.detail ?? "That request was not valid.",
  };
  return known[e.code] ?? e.detail ?? "Something went wrong. Try again.";
}
