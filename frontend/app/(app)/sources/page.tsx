import { Card, Chip, EmptyState, LoadError, PageTitle, SourceLink } from "@/components/ui";
import { ShieldCheck } from "@/components/icons";
import { sources } from "@/lib/api";
import { fmtDay, label } from "@/lib/format";

export const dynamic = "force-dynamic";

export default async function SourcesPage({ searchParams }: { searchParams: Promise<{ q?: string; type?: string }> }) {
  const { q = "", type = "" } = await searchParams;
  const s = await sources();
  const items = (s.data?.items ?? []).filter((i) => i.active && (!type || i.document_type === type) && (!q || `${i.name} ${i.url}`.toLowerCase().includes(q.toLowerCase())));
  const types = [...new Set((s.data?.items ?? []).map((i) => i.document_type))].sort();
  return (
    <>
      <PageTitle title="Sources" />
      <p className="max-w-2xl text-body-md text-light-on-surface-variant">Every page a reply may cite. A reply never links anywhere else.</p>
      <form method="get" className="flex flex-wrap gap-gutter-sm">
        <label className="flex flex-col font-label text-label-sm">Search<input name="q" defaultValue={q} className="min-h-[36px] rounded border border-light-outline-variant px-gutter-sm text-body-md" /></label>
        <label className="flex flex-col font-label text-label-sm">Type
          <select name="type" defaultValue={type} className="min-h-[36px] rounded border border-light-outline-variant px-gutter-sm text-body-md">
            <option value="">All</option>{types.map((t) => <option key={t} value={t}>{label(t)}</option>)}
          </select>
        </label>
        <button type="submit" className="self-end rounded border border-light-outline-variant px-gutter-md py-1.5 font-label text-label-md hover:bg-light-surface-container-low">Apply</button>
      </form>
      {s.error ? <LoadError code={s.error} /> : items.length === 0 ? (
        <Card><EmptyState icon={<ShieldCheck size={20} />} title="No source matches" hint="Clear the search or the type filter." /></Card>
      ) : (
        <Card className="overflow-x-auto p-0">
          <table className="w-full text-left text-body-md">
            <thead className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-md"><tr><th scope="col" className="p-gutter-md">Page</th><th scope="col" className="p-gutter-md">Type</th><th scope="col" className="p-gutter-md">Last checked</th><th scope="col" className="p-gutter-md">Freshness</th><th scope="col" className="p-gutter-md">Link</th></tr></thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.scheme_id} className="border-b border-light-outline-variant last:border-b-0">
                  <td className="p-gutter-md font-label">{i.name}{!!i.expected_absent?.length && <span className="mt-1 block font-body text-label-md text-light-on-surface-variant">Not on the page: {i.expected_absent.map(label).join(", ")}</span>}</td>
                  <td className="p-gutter-md"><Chip tone="grey">{label(i.document_type)}</Chip></td>
                  <td className="p-gutter-md tabular-nums">{i.last_checked ? fmtDay(i.last_checked) : "Never"}</td>
                  <td className="p-gutter-md">
                    {i.freshness === "fresh" ? <Chip tone="green">Fresh</Chip> : i.freshness === "stale" ? <Chip tone="amber">Stale, {i.age_days} days</Chip> : <Chip tone="grey">Not ingested yet</Chip>}
                  </td>
                  <td className="p-gutter-md"><SourceLink href={i.url} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </>
  );
}
