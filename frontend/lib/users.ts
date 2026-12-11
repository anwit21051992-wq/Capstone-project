// Users come from configuration with hashed passwords (arch §10.3, decision 9). Node only: uses scrypt.
import { randomBytes, scryptSync, timingSafeEqual } from "node:crypto";
import type { Role } from "./session";

export interface User {
  id: string;
  name: string;
  role: Role;
  hash: string; // scrypt$<salt hex>$<key hex>
}

export function hashPassword(password: string): string {
  const salt = randomBytes(16);
  const key = scryptSync(password, salt, 32);
  return `scrypt$${salt.toString("hex")}$${key.toString("hex")}`;
}

export function verifyPassword(password: string, stored: string): boolean {
  const [scheme, saltHex, keyHex] = stored.split("$");
  if (scheme !== "scrypt" || !saltHex || !keyHex) return false;
  const expected = Buffer.from(keyHex, "hex");
  const actual = scryptSync(password, Buffer.from(saltHex, "hex"), expected.length);
  return timingSafeEqual(actual, expected);
}

export function loadUsers(raw: string | undefined = process.env.FRONTEND_USERS): User[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as User[];
    return Array.isArray(parsed) ? parsed.filter((u) => u.id && u.role && u.hash) : [];
  } catch {
    return [];
  }
}

/** A person by id and password. Runs the hash even for an unknown id, so timing does not reveal which ids exist. */
export function authenticate(users: User[], id: string, password: string): User | null {
  const user = users.find((u) => u.id === id);
  const stored = user?.hash ?? hashPassword("not-a-real-password");
  const ok = verifyPassword(password, stored);
  return user && ok ? user : null;
}
