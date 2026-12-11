"use client";
import { useState } from "react";
import { Done } from "./ui";
import { Loader2, Send } from "./icons";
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
      setMsg({ ok: true, text: "Submitted. A draft will appear in the queue shortly." });
    } catch (err) {
      setMsg({ ok: false, text: explain(err) });
    }
    setBusy(false);
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-gutter-sm">
      <div className="flex flex-wrap gap-gutter-sm" aria-label="Example questions">
        {EXAMPLES.map((q) => (
          <button key={q} type="button" onClick={() => setText(q)} className="rounded-full border border-light-outline-variant px-gutter-md py-1 font-label text-label-md text-light-primary hover:bg-light-primary-container">{q}</button>
        ))}
      </div>
      <label className="flex flex-col gap-1 font-label text-label-md">Your question
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={2000} className="rounded border border-light-outline-variant bg-light-surface-container-lowest p-gutter-sm font-body text-body-md" />
      </label>
      <p className="text-label-md text-light-on-surface-variant">Personal details are removed before processing.</p>
      <div className="flex items-center gap-gutter-md">
        <button type="submit" disabled={busy || !text.trim()} className="inline-flex min-h-[40px] items-center gap-gutter-sm rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:opacity-60">
          {busy ? <Loader2 size={16} className="animate-spin" aria-hidden /> : <Send size={16} aria-hidden />}Submit question
        </button>
        {msg && (msg.ok ? <Done>{msg.text}</Done> : <p role="alert" className="font-label text-label-md text-light-on-error-container">{msg.text}</p>)}
      </div>
    </form>
  );
}
