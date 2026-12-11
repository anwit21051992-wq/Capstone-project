import { describe, expect, it } from "vitest";
import { authenticate, hashPassword, loadUsers, verifyPassword } from "@/lib/users";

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
  it("reads no user from missing or broken configuration", () => {
    expect(loadUsers(undefined)).toEqual([]);
    expect(loadUsers("not json")).toEqual([]);
  });
});
