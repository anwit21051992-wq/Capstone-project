// Server-side data access (server components): calls the backend directly with the service credential.
// Client components use lib/client.ts, which goes through the /api proxy and never sees the credential.
import { cookies } from "next/headers";
import { SESSION_COOKIE, readSession, type Session } from "./session";
import type { Alert, DraftDetail, Explainer, Pulse, PulseDetail, QueueItem, Run, Signal, Source } from "./types";

export async function currentSession(): Promise<Session | null> {
  const jar = await cookies();
  return readSession(jar.get(SESSION_COOKIE)?.value, process.env.SESSION_SECRET ?? "");
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
  ) {
    super(`${status} ${code}`);
  }
}

async function get<T>(path: string): Promise<T> {
  const base = (process.env.BACKEND_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
  const res = await fetch(`${base}/api/${path}`, {
    headers: { authorization: `Bearer ${process.env.API_TOKEN ?? ""}` },
    cache: "no-store",
  });
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { error?: string };
    throw new ApiError(res.status, body.error ?? "error");
  }
  return (await res.json()) as T;
}

/** Fetch, or a stated failure: a page shows "could not load" rather than an empty list that looks like "nothing". */
export async function load<T>(path: string): Promise<{ data: T | null; error: string | null }> {
  try {
    return { data: await get<T>(path), error: null };
  } catch (e) {
    return { data: null, error: e instanceof ApiError ? e.code : "backend_unreachable" };
  }
}

export const queue = (status?: string) => load<{ count: number; items: QueueItem[] }>(`queue${status ? `?status=${status}` : ""}`);
export const draft = (id: string) => load<DraftDetail>(`drafts/${id}`);
export const pulses = () => load<{ count: number; items: Pulse[]; target_doc_url?: string | null }>("pulses?limit=30");
export const pulse = (id: string) => load<PulseDetail>(`pulses/${id}`);
export const pulseSignals = (id: string) => load<{ signals: Signal[] }>(`pulses/${id}/signals`);
export const runs = () => load<{ items: Run[] }>("runs?pipeline=weekly_loop&limit=8");
export const sources = () => load<{ count: number; stale_after_days: number; items: Source[] }>("sources");
export const openSignals = () => load<{ count: number; signals: Signal[] }>("signals");
export const alerts = () => load<{ count: number; items: Alert[] }>("alerts");
export const explainers = async (retired: boolean) => {
  const r = await load<{ explainers: Explainer[]; retired?: Explainer[] }>(`explainers${retired ? "?include_retired=true" : ""}`);
  return { error: r.error, items: r.data ? [...r.data.explainers, ...(r.data.retired ?? [])] : [] };
};
