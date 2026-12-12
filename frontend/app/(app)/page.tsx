import Link from "next/link";
import { QuestionForm } from "@/components/QuestionForm";
import { Chip, LoadError } from "@/components/ui";
import { CheckCircle2, Clock, Info, Monitor } from "@/components/icons";
import { currentSession, openSignals, queue } from "@/lib/api";

export const dynamic = "force-dynamic";

const CARD = "flex h-full flex-col justify-between gap-gutter-md rounded-md border border-light-outline-variant bg-light-surface-container-lowest p-gutter-lg shadow-sm";
const LINK = "font-label text-label-lg text-light-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-light-primary rounded-sm";

export default async function Home() {
  const [session, q, sig] = await Promise.all([currentSession(), queue(), openSignals()]);
  const waiting = q.data?.count ?? 0;
  const urgent = q.data?.items.filter((i) => i.priority === "P1").length ?? 0;
  const signals = sig.data?.count ?? 0;
  const linked = sig.data?.signals.reduce((n, s) => n + s.count, 0) ?? 0;
  return (
    <div className="mx-auto flex w-full max-w-[960px] flex-col gap-gutter-lg">
      <section aria-label="Welcome" className="flex flex-col gap-gutter-xs">
        <h1 className="font-headline text-headline-lg text-light-on-surface">{session?.name ? `Welcome back, ${session.name}` : "Welcome back"}</h1>
        <p className="max-w-prose font-body text-body-lg text-light-on-surface-variant">
          Draft facts-only answers to mutual-fund fee questions and track weekly app-review signals in one auditable workspace.
        </p>
      </section>

      <section aria-labelledby="try-question-heading" className="flex flex-col gap-gutter-md rounded-md border border-light-outline-variant bg-light-surface-container-lowest p-gutter-lg shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-gutter-sm">
          <h2 id="try-question-heading" className="font-headline text-headline-md text-light-on-surface">Try a question</h2>
          <Chip tone="blue" icon={<Info size={14} aria-hidden />}>Facts-only fee schedules</Chip>
        </div>
        <QuestionForm />
      </section>

      <section aria-label="Workspace summary" className="grid grid-cols-1 items-stretch gap-gutter-lg md:grid-cols-2">
        <article className={CARD}>
          {q.error ? <LoadError code={q.error} /> : (
            <>
              <div className="flex flex-col gap-gutter-sm">
                <div className="flex items-center justify-between gap-gutter-sm">
                  <h2 className="font-title text-title-md text-light-on-surface">
                    Waiting for review: <Link href="/queue" className="tabular-nums text-light-primary hover:underline">{waiting}</Link>
                  </h2>
                  {waiting === 0
                    ? <Chip tone="green" icon={<CheckCircle2 size={14} aria-hidden />}>All clear</Chip>
                    : <Chip tone="amber" icon={<Clock size={14} aria-hidden />}>Pending review</Chip>}
                </div>
                <p className="font-body text-body-md text-light-on-surface-variant">
                  {waiting === 0
                    ? "No fee drafts waiting right now. New customer questions will appear here automatically."
                    : "AI-drafted replies to customer fee questions, each awaiting single-item sign-off."}
                </p>
              </div>
              <div className="flex items-center justify-between gap-gutter-sm border-t border-light-outline-variant pt-gutter-sm">
                <span className="font-label text-label-md tabular-nums text-light-on-surface-variant">
                  {urgent > 0 ? <Link href="/queue" className="text-light-primary hover:underline">{urgent} P1 urgent</Link> : "No P1 urgent"}
                </span>
                <Link href="/queue" className={LINK}>Open Queue →</Link>
              </div>
            </>
          )}
        </article>

        <article className={CARD}>
          {sig.error ? <LoadError code={sig.error} /> : (
            <>
              <div className="flex flex-col gap-gutter-sm">
                <div className="flex items-center justify-between gap-gutter-sm">
                  <h2 className="font-title text-title-md text-light-on-surface">
                    Open support signals: <Link href="/pulse" className="tabular-nums text-light-primary hover:underline">{signals}</Link>
                  </h2>
                  {signals === 0
                    ? <Chip tone="green" icon={<CheckCircle2 size={14} aria-hidden />}>Up to date</Chip>
                    : <Chip tone="blue" icon={<Monitor size={14} aria-hidden />}>Weekly Pulse</Chip>}
                </div>
                <p className="font-body text-body-md text-light-on-surface-variant">
                  {signals === 0
                    ? "No open support signals. One opens when the same question is asked 5 times in 7 days."
                    : "Fee questions asked repeatedly, waiting to be reported in the next weekly pulse."}
                </p>
              </div>
              <div className="flex items-center justify-between gap-gutter-sm border-t border-light-outline-variant pt-gutter-sm">
                <span className="font-label text-label-md tabular-nums text-light-on-surface-variant">
                  {signals > 0 ? `${linked} linked question${linked === 1 ? "" : "s"}` : "No linked questions"}
                </span>
                <Link href="/pulse" className={LINK}>View Pulse →</Link>
              </div>
            </>
          )}
        </article>
      </section>
    </div>
  );
}
