import Link from "next/link";
import { QuestionForm } from "@/components/QuestionForm";
import { Card, EmptyState, LoadError, PageTitle } from "@/components/ui";
import { Inbox } from "@/components/icons";
import { openSignals, pulses, queue } from "@/lib/api";

export const dynamic = "force-dynamic";

export default async function Home() {
  const [q, p, sig] = await Promise.all([queue(), pulses(), openSignals()]);
  const latest = p.data?.items.find((x) => x.status !== "preview") ?? null;
  return (
    <>
      <PageTitle title="Home" />
      <p className="max-w-2xl text-body-lg text-light-on-surface-variant">
        Review drafted replies to customer fee questions, one at a time, and read the weekly pulse of app-review themes.
      </p>
      <div className="grid gap-gutter-md md:grid-cols-2">
        <Card>
          <h2 className="mb-gutter-sm font-title text-title-md">Waiting for review</h2>
          {q.error ? <LoadError code={q.error} /> : q.data!.count === 0 ? (
            <EmptyState icon={<Inbox size={20} />} title="Nothing is waiting" hint="New questions appear here with a draft to review." />
          ) : (
            <Link href="/queue" className="flex items-baseline gap-gutter-sm">
              <span className="font-headline text-headline-lg tabular-nums">{q.data!.count}</span>
              <span className="text-light-primary hover:underline">open the queue</span>
            </Link>
          )}
        </Card>
        <Card>
          <h2 className="mb-gutter-sm font-title text-title-md">Latest weekly pulse</h2>
          {p.error ? <LoadError code={p.error} /> : latest ? (
            <Link href="/pulse" className="text-light-primary hover:underline">{latest.status === "published" ? "Published" : latest.status.replace(/_/g, " ")}, {latest.word_count} words</Link>
          ) : (
            <EmptyState icon={<Inbox size={20} />} title="No pulse yet" hint="The first pulse appears after the first weekly run." />
          )}
        </Card>
      </div>
      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Open support signals</h2>
        {sig.error ? <LoadError code={sig.error} /> : sig.data!.count === 0 ? (
          <EmptyState icon={<Inbox size={20} />} title="No open signal" hint="One opens when the same question is asked 5 times in 7 days." />
        ) : (
          <Link href="/pulse" className="flex items-baseline gap-gutter-sm">
            <span className="font-headline text-headline-lg tabular-nums">{sig.data!.count}</span>
            <span className="text-light-primary hover:underline">waiting for the next pulse</span>
          </Link>
        )}
      </Card>
      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Try a question</h2>
        <QuestionForm />
      </Card>
    </>
  );
}
