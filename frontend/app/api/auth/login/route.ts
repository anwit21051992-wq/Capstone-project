import { NextResponse } from "next/server";
import { CSRF_COOKIE, SESSION_COOKIE, SESSION_SECONDS, csrfToken, signSession } from "@/lib/session";
import { authenticate, loadUsers } from "@/lib/users";

export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const { id = "", password = "" } = (await req.json().catch(() => ({}))) as { id?: string; password?: string };
  const secret = process.env.SESSION_SECRET ?? "";
  const user = authenticate(loadUsers(), String(id), String(password));
  if (!user) return NextResponse.json({ error: "invalid_credentials" }, { status: 401 });
  const value = await signSession(
    { id: user.id, name: user.name, role: user.role, exp: Math.floor(Date.now() / 1000) + SESSION_SECONDS },
    secret,
  );
  const res = NextResponse.json({ id: user.id, name: user.name, role: user.role });
  const secure = process.env.NODE_ENV === "production";
  res.cookies.set(SESSION_COOKIE, value, { httpOnly: true, secure, sameSite: "lax", path: "/", maxAge: SESSION_SECONDS });
  // The CSRF token is readable by the page (it sends it back in a header); it is useless without the session cookie.
  res.cookies.set(CSRF_COOKIE, await csrfToken(value, secret), { httpOnly: false, secure, sameSite: "lax", path: "/", maxAge: SESSION_SECONDS });
  return res;
}
