// Signed session cookie and CSRF token, on Web Crypto so the same code runs in middleware and route handlers.
// The cookie holds who the person is and when it ends; it is HMAC-signed, HttpOnly and never readable by scripts.

export type Role = "support_agent" | "product_manager" | "admin";
export interface Session {
  id: string;
  name: string;
  role: Role;
  exp: number; // epoch seconds
}

export const SESSION_COOKIE = "gl_session";
export const CSRF_COOKIE = "gl_csrf";
export const SESSION_SECONDS = 8 * 60 * 60;

const enc = new TextEncoder();

function b64url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(text: string): Uint8Array {
  const pad = "=".repeat((4 - (text.length % 4)) % 4);
  const bin = atob(text.replace(/-/g, "+").replace(/_/g, "/") + pad);
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

async function hmac(secret: string, data: string): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(data)));
}

function same(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

export function requireSecret(secret: string | undefined): string {
  if (!secret || secret.length < 32) throw new Error("SESSION_SECRET must be at least 32 characters");
  return secret;
}

export async function signSession(session: Session, secret: string): Promise<string> {
  const body = b64url(enc.encode(JSON.stringify(session)));
  return `${body}.${b64url(await hmac(requireSecret(secret), body))}`;
}

export async function readSession(
  cookie: string | undefined,
  secret: string,
  now: number = Math.floor(Date.now() / 1000),
): Promise<Session | null> {
  if (!cookie) return null;
  const [body, sig] = cookie.split(".");
  if (!body || !sig) return null;
  try {
    if (!same(await hmac(requireSecret(secret), body), fromB64url(sig))) return null;
    const session = JSON.parse(new TextDecoder().decode(fromB64url(body))) as Session;
    if (typeof session.exp !== "number" || session.exp <= now) return null;
    if (!["support_agent", "product_manager", "admin"].includes(session.role)) return null;
    return session;
  } catch {
    return null;
  }
}

/** The CSRF token for a session: derived from the signed cookie, so it cannot be guessed or reused across sessions. */
export async function csrfToken(sessionCookie: string, secret: string): Promise<string> {
  return b64url(await hmac(requireSecret(secret), `csrf:${sessionCookie}`));
}

export async function csrfValid(sessionCookie: string, header: string | null, secret: string): Promise<boolean> {
  if (!header) return false;
  return same(enc.encode(await csrfToken(sessionCookie, secret)), enc.encode(header));
}
