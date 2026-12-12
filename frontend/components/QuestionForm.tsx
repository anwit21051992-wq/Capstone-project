"use client";
import Link from "next/link";
import { useState } from "react";
import { CheckCircle2, CircleHelp, Loader2, Shield } from "./icons";
import { explain, send } from "@/lib/client";

export const EXAMPLES = [
  "What is the exit load on HDFC Mid Cap?",
  "Is there a fee to redeem early?",
  "What does the expense ratio mean?",
];

/** Submit a question; personal details are removed on the server before anything else (arch §9). */
export function QuestionForm() {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!text.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      await send("POST", "questions", { question: text });
      setText("");
      setMsg({ ok: true, text: "Submitted. A draft will be added to the queue for review." });
    } catch (err) {
      setMsg({ ok: false, text: explain(err) });
    }
    setBusy(false);
  }
  return (
    <>
      <div className="flex flex-wrap gap-gutter-sm" role="group" aria-label="Example questions">
        {EXAMPLES.map((q) => (
          <button key={q} type="button" onClick={() => setText(q)} className="inline-flex items-center gap-gutter-xs rounded border border-light-outline-variant bg-light-surface-container-low px-gutter-sm py-gutter-xs text-left text-light-on-surface transition-colors duration-state-change hover:border-light-primary hover:bg-light-primary-container/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-light-primary">
            <CircleHelp size={16} className="shrink-0 text-light-primary" aria-hidden />
            <span className="font-label text-label-md">{q}</span>
          </button>
        ))}
      </div>
      <form onSubmit={submit} className="flex flex-col gap-gutter-sm">
        <label htmlFor="question-input" className="sr-only">Ask a mutual-fund fee question</label>
        <textarea id="question-input" value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={2000} placeholder="Ask about exit loads, stamp duty, or expense ratios..." className="w-full rounded border border-light-outline-variant bg-light-surface-container-lowest p-gutter-md font-body text-body-lg text-light-on-surface placeholder:text-light-outline focus:border-light-primary focus:outline-none focus:ring-2 focus:ring-light-primary" />
        <div className="flex flex-wrap items-center justify-between gap-gutter-md">
          <p className="flex items-center gap-1.5 font-label text-label-md text-light-on-surface-variant">
            <Shield size={16} className="shrink-0 text-light-outline" aria-hidden />
            <span>Personal details are removed before processing.</span>
          </p>
          <button type="submit" disabled={busy || !text.trim()} className="inline-flex min-h-[40px] shrink-0 items-center justify-center gap-gutter-sm whitespace-nowrap rounded bg-light-primary px-gutter-md py-gutter-sm font-label text-label-lg text-light-on-primary transition-colors duration-state-change hover:bg-light-on-primary-container focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-light-primary disabled:opacity-60">
            {busy && <Loader2 size={16} className="animate-spin" aria-hidden />}Submit question
          </button>
        </div>
      </form>
      {msg && (msg.ok ? (
        <div role="status" className="flex items-center justify-between gap-gutter-sm rounded border border-light-outline-variant bg-light-success-container p-gutter-sm text-light-on-success-container">
          <span className="flex items-center gap-gutter-xs font-label text-label-md"><CheckCircle2 size={16} className="shrink-0" aria-hidden />{msg.text}</span>
          <Link href="/queue" className="shrink-0 font-label text-label-md text-light-primary hover:underline">View in Queue →</Link>
        </div>
      ) : (
        <p role="alert" className="font-label text-label-md text-light-on-error-container">{msg.text}</p>
      ))}
    </>
  );
}
