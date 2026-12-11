import Link from "next/link";
import { Card, Chip, EmptyState, LoadError, PageTitle, SourceLink } from "@/components/ui";
import { RetireButton } from "@/components/RetireButton";
import { BookOpen } from "@/components/icons";
import { currentSession, explainers } from "@/lib/api";
import { can } from "@/lib/access";
import { fmtDate, label } from "@/lib/format";

export const dynamic = "force-dynamic";

export default async function ExplainersPage({ searchParams }: { searchParams: Promise<{ retired?: string }> }) {
  const showRetired = (await searchParams).retired === "1";
  const [session, ex] = await Promise.all([currentSession(), explainers(showRetired)]);
  return (
    <>
      <PageTitle title="Explainers">
        <Link href={showRetired ? "/explainers" : "/explainers?retired=1"} className="rounded border border-light-outline-variant px-gutter-md py-1.5 font-label text-label-md hover:bg-light-surface-container-low">
          {showRetired ? "Hide retired" : "Show retired"}
        </Link>
      </PageTitle>
      {ex.error ? <LoadError code={ex.error} /> : !ex.items.length ? (
        <Card><EmptyState icon={<BookOpen size={20} />} title="No explainer is published" hint="The weekly run publishes a fee explainer. Until then, fee questions are answered from the sources." /></Card>
      ) : (
        <div className="flex flex-col gap-gutter-md">
          {ex.items.map((e) => (
            <Card key={e.explainer_id} className={e.active ? "" : "opacity-70"}>
              <div className="flex flex-wrap items-center justify-between gap-gutter-sm">
                <div className="flex flex-wrap items-center gap-gutter-sm">
                  <h2 className="font-title text-title-md">{label(e.fee_topic)}</h2>
                  <Chip tone={e.active ? "green" : "red"}>{e.active ? "Active" : `Retired ${fmtDate(e.retired_at)}`}</Chip>
                  {(e.pending_drafts ?? 0) > 0 && <Chip tone="amber">Pending drafts: {e.pending_drafts}</Chip>}
                </div>
                {e.active && can.retireExplainer(session!.role) && <RetireButton id={e.explainer_id} topic={label(e.fee_topic)} pending={e.pending_drafts ?? 0} />}
              </div>
              <div className="mt-gutter-sm whitespace-pre-wrap text-body-md">{e.content}</div>
              <ul className="mt-gutter-sm flex flex-col gap-1" aria-label="Sources">{e.source_links.map((l) => <li key={l}><SourceLink href={l} /></li>)}</ul>
              <p className="mt-gutter-sm flex flex-wrap gap-gutter-md font-label text-label-md text-light-on-surface-variant">
                <span>Last checked {fmtDate(e.last_checked)}</span>
                <span className="tabular-nums">Offered {e.offered_count}</span>
                <span className="tabular-nums">Reused {e.reuse_count}</span>
                <span className="font-mono text-mono-sm">{e.explainer_id}</span>
              </p>
            </Card>
          ))}
        </div>
      )}
    </>
  );
}
