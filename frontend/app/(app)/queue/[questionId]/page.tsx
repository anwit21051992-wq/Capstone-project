import { QueueList } from "@/components/QueueList";
import { ApprovalPane } from "@/components/ApprovalPane";
import { EmptyState, LoadError, PageTitle } from "@/components/ui";
import { MessageSquare } from "@/components/icons";
import { currentSession, draft, load, queue } from "@/lib/api";

export const dynamic = "force-dynamic";

export default async function QuestionPage({
  params, searchParams,
}: { params: Promise<{ questionId: string }>; searchParams: Promise<{ priority?: string; type?: string }> }) {
  const { questionId } = await params;
  const filters = await searchParams;
  const [session, q, status] = await Promise.all([currentSession(), queue("drafted,needs_human"), load<{ current_draft_id: string | null }>(`questions/${questionId}`)]);
  const detail = status.data?.current_draft_id ? await draft(status.data.current_draft_id) : null;
  return (
    <>
      <PageTitle title="Queue" />
      <div className="grid gap-gutter-md lg:grid-cols-[2fr_3fr]">
        {q.error ? <LoadError code={q.error} /> : <QueueList items={q.data!.items} selected={questionId} filters={filters} />}
        <div>
          {status.error ? <LoadError code={status.error === "question_not_found" ? "not_found" : status.error} /> : !detail ? (
            <div className="rounded-md border border-light-outline-variant bg-light-surface-container-lowest">
              <EmptyState icon={<MessageSquare size={20} />} title="No draft yet" hint="The question is still being processed. Reload in a moment." />
            </div>
          ) : detail.error ? <LoadError code={detail.error} /> : (
            <ApprovalPane key={`${detail.data!.draft.draft_id}`} detail={detail.data!} role={session!.role} />
          )}
        </div>
      </div>
    </>
  );
}
