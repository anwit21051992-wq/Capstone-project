"use client";
import { LogOut } from "./icons";

export function SignOut() {
  return (
    <button type="button" onClick={async () => { await fetch("/api/auth/logout", { method: "POST" }); window.location.href = "/login"; }}
      className="inline-flex min-h-[36px] w-full items-center justify-center gap-1 rounded border border-light-outline-variant bg-light-surface-container-lowest px-gutter-sm py-1.5 font-label text-label-md text-light-on-surface-variant hover:bg-light-surface-container-low hover:text-light-on-surface">
      <LogOut size={16} aria-hidden /> Sign out
    </button>
  );
}
