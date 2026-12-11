"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Loader2, Play } from "./icons";
import { explain, send } from "@/lib/client";

/** A manual run is a preview: it claims no review and publishes nothing, so it is safe to repeat. */
export function PreviewButton() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <div className="flex flex-col items-end gap-1">
      <button type="button" disabled={busy} title="A preview publishes nothing and consumes no support signal"
        onClick={async () => {
          setBusy(true); setMsg(null);
          try { await send("POST", "pulses/preview"); setMsg("Preview started. Reload in a minute to see it."); setTimeout(() => router.refresh(), 5000); }
          catch (e) { setMsg(explain(e)); }
          setBusy(false);
        }}
        className="inline-flex min-h-[40px] items-center gap-gutter-sm rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:opacity-60">
        {busy ? <Loader2 size={16} className="animate-spin" aria-hidden /> : <Play size={16} aria-hidden />}Run preview
      </button>
      {msg && <p role="status" className="font-label text-label-sm text-light-on-surface-variant">{msg}</p>}
    </div>
  );
}
