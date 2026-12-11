import { QueueList } from "@/components/QueueList";
import { EmptyState, LoadError, PageTitle } from "@/components/ui";
import { MessageSquare } from "@/components/icons";
import { queue } from "@/lib/api";

export const dynamic = "force-dynamic";

export default async function QueuePage({ searchParams }: { searchParams: Promise<{ priority?: string; type?: string }> }) {
  const filters = await searchParams;
  const q = await queue();
  return (
    <>
      <PageTitle title="Queue" />
      {q.error ? <LoadError code={q.error} /> : (
        <div className="grid gap-gutter-md lg:grid-cols-[2fr_3fr]">
          <QueueList items={q.data!.items} filters={filters} />
          <div className="hidden rounded-md border border-light-outline-variant bg-light-surface-container-lowest lg:block">
            <EmptyState icon={<MessageSquare size={20} />} title="Select a question" hint="Its draft, the reasons behind it and the actions appear here." />
          </div>
        </div>
      )}
    </>
  );
}
