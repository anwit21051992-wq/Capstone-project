"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Chip } from "./ui";
import { Loader2 } from "./icons";
import { explain, send } from "@/lib/client";

/** Creates the Gmail draft of this pulse. It only makes a draft: nothing is sent from here. */
export function EmailDraftButton({ pulseId, created }: { pulseId: string; created: boolean }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(created);
  const [msg, setMsg] = useState<string | null>(null);
  if (done) return <Chip tone="green">Email draft created</Chip>;
  return (
    <span className="inline-flex flex-col gap-1">
      <button type="button" disabled={busy} title="Creates a draft in Gmail. Nothing is sent."
        onClick={async () => {
          setBusy(true); setMsg(null);
          try { await send("POST", `pulses/${pulseId}/email-draft`); setDone(true); router.refresh(); }
          catch (e) { setMsg(explain(e)); }
          setBusy(false);
        }}
        className="inline-flex min-h-[40px] items-center gap-gutter-sm rounded border border-light-outline-variant px-gutter-md font-label text-label-lg hover:bg-light-surface-container-low disabled:opacity-60">
        {busy && <Loader2 size={16} className="animate-spin" aria-hidden />}Create email draft
      </button>
      {msg && <span role="alert" className="font-label text-label-sm text-light-error">{msg}</span>}
    </span>
  );
}
