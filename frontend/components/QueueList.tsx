import Link from "next/link";
import { CanonicalBadge, Chip, DraftTypeTag, EmptyState, PriorityChip, ReviewerChip, cx } from "./ui";
import { Inbox } from "./icons";
import { ago } from "@/lib/format";
import type { QueueItem } from "@/lib/types";

export function QueueList({ items, selected, filters }: { items: QueueItem[]; selected?: string; filters: { priority?: string; type?: string } }) {
  const shown = items.filter((i) => (!filters.priority || i.priority === filters.priority) && (!filters.type || i.draft_type === filters.type));
  return (
    <section aria-label="Questions waiting for review" className="rounded-md border border-light-outline-variant bg-light-surface-container-lowest">
      <form className="flex flex-wrap gap-gutter-sm border-b border-light-outline-variant p-gutter-md" method="get">
        <label className="flex flex-col font-label text-label-sm">Priority
          <select name="priority" defaultValue={filters.priority ?? ""} className="min-h-[36px] rounded border border-light-outline-variant px-gutter-sm text-body-md">
            <option value="">All</option><option>P1</option><option>P2</option><option>P3</option>
          </select>
        </label>
        <label className="flex flex-col font-label text-label-sm">Draft type
          <select name="type" defaultValue={filters.type ?? ""} className="min-h-[36px] rounded border border-light-outline-variant px-gutter-sm text-body-md">
            <option value="">All</option>
            {["answer", "canonical_answer", "refusal", "performance_redirect", "clarify", "not_covered", "needs_human"].map((t) => <option key={t} value={t}>{t.replace(/_/g, " ")}</option>)}
          </select>
        </label>
        <button type="submit" className="self-end rounded border border-light-outline-variant px-gutter-md py-1.5 font-label text-label-md hover:bg-light-surface-container-low">Apply</button>
      </form>
      {shown.length === 0 ? (
        <EmptyState icon={<Inbox size={20} />} title={items.length ? "No question matches these filters" : "No questions are waiting"} hint={items.length ? "Clear a filter to see the rest." : "New questions appear here with a draft to review."} />
      ) : (
        <ul>
          {shown.map((i) => (
            <li key={i.question_id} className={cx("border-b border-light-outline-variant last:border-b-0", selected === i.question_id && "bg-light-primary-container")}>
              <Link href={`/queue/${i.question_id}`} aria-current={selected === i.question_id ? "true" : undefined} className="flex flex-col gap-gutter-sm p-gutter-md">
                <span className="flex flex-wrap items-center gap-gutter-sm">
                  <PriorityChip priority={i.priority} />
                  <DraftTypeTag type={i.draft_type} />
                  <ReviewerChip status={i.reviewer_status} />
                  {i.status === "needs_human" && <Chip tone="amber">Needs a person</Chip>}
                  {i.canonical_explainer_id && <CanonicalBadge id={i.canonical_explainer_id} active={i.canonical_active} />}
                </span>
                <span className="line-clamp-2 text-body-md">{i.text}</span>
                <span className="font-label text-label-sm text-light-on-surface-variant">{i.team ?? "No team"} · received {ago(i.received_at)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
