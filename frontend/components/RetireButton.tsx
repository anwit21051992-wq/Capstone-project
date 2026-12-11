"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Ban, Loader2 } from "./icons";
import { explain, send } from "@/lib/client";

export function RetireButton({ id, topic, pending }: { id: string; topic: string; pending: number }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} className="inline-flex min-h-[36px] items-center gap-1 rounded border border-light-outline-variant px-gutter-sm font-label text-label-md text-light-error hover:bg-light-error-container"><Ban size={14} aria-hidden />Retire</button>
      {open && (
        <div role="dialog" aria-modal="true" aria-labelledby={`retire-${id}`} className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-gutter-md">
          <div className="w-full max-w-md rounded-md bg-light-surface-container-lowest p-gutter-lg">
            <h2 id={`retire-${id}`} className="font-headline text-headline-md">Retire the {topic} explainer?</h2>
            <p className="mt-gutter-sm text-body-md">
              {pending > 0 ? `${pending} draft${pending === 1 ? "" : "s"} still use${pending === 1 ? "s" : ""} this explainer. They cannot be approved after it is retired; they can be edited or refined.` : "No waiting draft uses it. New questions will no longer reuse it."}
            </p>
            {error && <p role="alert" className="mt-gutter-sm text-light-on-error-container">{error}</p>}
            <div className="mt-gutter-lg flex justify-end gap-gutter-sm">
              <button type="button" onClick={() => setOpen(false)} className="min-h-[40px] rounded border border-light-outline-variant px-gutter-md font-label text-label-md">Cancel</button>
              <button type="button" disabled={busy} onClick={async () => {
                setBusy(true); setError(null);
                try { await send("POST", `explainers/${id}/retire`); setOpen(false); router.refresh(); } catch (e) { setError(explain(e)); }
                setBusy(false);
              }} className="inline-flex min-h-[40px] items-center gap-1 rounded bg-light-error px-gutter-md font-label text-label-lg text-light-on-error disabled:opacity-60">
                {busy && <Loader2 size={14} className="animate-spin" aria-hidden />}Retire
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
