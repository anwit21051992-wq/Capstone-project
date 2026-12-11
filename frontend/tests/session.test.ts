import { describe, expect, it } from "vitest";
import { csrfToken, csrfValid, readSession, signSession, type Session } from "@/lib/session";

const SECRET = "x".repeat(40);
const S: Session = { id: "u1", name: "Ana Rao", role: "support_agent", exp: 2_000_000_000 };

describe("session cookie", () => {
  it("round-trips", async () => {
    const c = await signSession(S, SECRET);
    expect(await readSession(c, SECRET, 1_900_000_000)).toEqual(S);
  });
  it("rejects a tampered body, a wrong secret and an expired session", async () => {
    const c = await signSession(S, SECRET);
    const [body, sig] = c.split(".");
    const forged = btoa(JSON.stringify({ ...S, role: "admin" })).replace(/=+$/, "");
    expect(await readSession(`${forged}.${sig}`, SECRET, 1)).toBeNull();
    expect(await readSession(c, "y".repeat(40), 1)).toBeNull();
    expect(await readSession(c, SECRET, S.exp)).toBeNull();
    expect(await readSession(undefined, SECRET)).toBeNull();
    expect(await readSession(`${body}`, SECRET)).toBeNull();
  });
  it("refuses a short secret", async () => {
    await expect(signSession(S, "short")).rejects.toThrow();
  });
  it("binds the CSRF token to the session", async () => {
    const a = await signSession(S, SECRET);
    const b = await signSession({ ...S, id: "u2" }, SECRET);
    const t = await csrfToken(a, SECRET);
    expect(await csrfValid(a, t, SECRET)).toBe(true);
    expect(await csrfValid(b, t, SECRET)).toBe(false);
    expect(await csrfValid(a, null, SECRET)).toBe(false);
    expect(await csrfValid(a, "nope", SECRET)).toBe(false);
  });
});
