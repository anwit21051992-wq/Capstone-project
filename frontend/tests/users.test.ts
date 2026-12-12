import { describe, expect, it } from "vitest";
import { DEMO_LOGIN, authenticate, demoMode, hashPassword, loadUsers, verifyPassword } from "@/lib/users";

describe("users", () => {
  it("hashes with a fresh salt and verifies", () => {
    const a = hashPassword("pw");
    expect(a).not.toBe(hashPassword("pw"));
    expect(verifyPassword("pw", a)).toBe(true);
    expect(verifyPassword("other", a)).toBe(false);
    expect(verifyPassword("pw", "garbage")).toBe(false);
  });
  it("authenticates by id and password only", () => {
    const users = [{ id: "u1", name: "Ana", role: "admin" as const, hash: hashPassword("pw") }];
    expect(authenticate(users, "u1", "pw")?.name).toBe("Ana");
    expect(authenticate(users, "u1", "bad")).toBeNull();
    expect(authenticate(users, "nobody", "pw")).toBeNull();
  });
  it("reads no user from broken configuration", () => {
    expect(loadUsers("not json")).toEqual([]);
    expect(demoMode("not json")).toBe(false); // a broken list must not quietly open the demo login
  });
  it("offers one demo admin only when no users are configured", () => {
    for (const none of [undefined, "", "   "]) {
      const users = loadUsers(none);
      expect(users).toHaveLength(1);
      expect(users[0].role).toBe("admin");
      expect(authenticate(users, DEMO_LOGIN.id, DEMO_LOGIN.password)?.id).toBe("demo");
      expect(authenticate(users, DEMO_LOGIN.id, "wrong")).toBeNull();
    }
  });
  it("is gone as soon as real users are configured", () => {
    const real = JSON.stringify([{ id: "u1", name: "Ana", role: "admin", hash: hashPassword("pw") }]);
    expect(demoMode(real)).toBe(false);
    expect(authenticate(loadUsers(real), DEMO_LOGIN.id, DEMO_LOGIN.password)).toBeNull();
  });
});
