"use client";
import { useState } from "react";
import { AlertTriangle, Loader2 } from "@/components/icons";

export function LoginForm() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError(null);
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ id: form.get("id"), password: form.get("password") }),
    }).catch(() => null);
    if (res?.ok) { window.location.href = "/"; return; }
    setError(res ? "Wrong user ID or password." : "The server could not be reached.");
    setBusy(false);
  }
  const field = "min-h-[40px] w-full rounded border border-light-outline-variant bg-light-surface-container-lowest px-gutter-sm font-body text-body-md";
  return (
    <form onSubmit={submit} className="flex flex-col gap-gutter-md" noValidate>
      <label className="flex flex-col gap-1 font-label text-label-md">User ID<input name="id" autoComplete="username" required className={field} /></label>
      <label className="flex flex-col gap-1 font-label text-label-md">Password<input name="password" type="password" autoComplete="current-password" required className={field} /></label>
      {error && <p role="alert" className="flex items-center gap-gutter-sm rounded bg-light-error-container p-gutter-sm font-label text-label-md text-light-on-error-container"><AlertTriangle size={16} aria-hidden />{error}</p>}
      <button type="submit" disabled={busy} className="inline-flex min-h-[40px] items-center justify-center gap-gutter-sm rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:opacity-60">
        {busy && <Loader2 size={16} className="animate-spin" aria-hidden />}Sign in
      </button>
    </form>
  );
}
