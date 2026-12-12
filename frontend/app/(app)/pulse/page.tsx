import Link from "next/link";
import { Card, Chip, EmptyState, LoadError, PageTitle, SourceLink, type Tone } from "@/components/ui";
import { EmailDraftButton } from "@/components/EmailDraftButton";
import { PreviewButton } from "@/components/PreviewButton";
import { PulsePicker } from "@/components/PulsePicker";
import { ReviewList } from "@/components/ReviewList";
import { TrendBar } from "@/components/TrendBar";
import { Activity } from "@/components/icons";
import { currentSession, pulse, pulseSignals, pulses, runs } from "@/lib/api";
import type { PulseDetail } from "@/lib/types";
import { can } from "@/lib/access";
import { fmtDate, fmtDay, fmtTime, label } from "@/lib/format";

export const dynamic = "force-dynamic";

const STATUS: Record<string, { tone: Tone; text: string }> = {
  published: { tone: "green", text: "Published" },
  partially_published: { tone: "amber", text: "Partially published" },
  validated: { tone: "amber", text: "Stored, not yet published" },
  preview: { tone: "blue", text: "Preview" },
};

export default async function PulsePage({ searchParams }: { searchParams: Promise<{ pulse?: string }> }) {
  const session = (await currentSession())!;
  const { pulse: wanted } = await searchParams;
  const list = await pulses();
  const items = list.data?.items ?? [];
  const latest = items.find((p) => p.pulse_id === wanted) ?? items[0];
  const options = items.map((p) => ({
    id: p.pulse_id,
    label: `${p.window_start && p.window_end ? `${fmtDay(p.window_start)} to ${fmtDay(p.window_end)}` : fmtDay(p.generated_at ?? "")} · ${STATUS[p.status]?.text ?? label(p.status)}`,
  }));
  const docUrl = latest?.doc_url ?? list.data?.target_doc_url ?? null;
  const [detail, signals, log] = await Promise.all([latest ? pulse(latest.pulse_id) : null, latest ? pulseSignals(latest.pulse_id) : null, runs()]);
  const s = latest ? (STATUS[latest.status] ?? { tone: "grey" as Tone, text: label(latest.status) }) : null;
  return (
    <>
      <PageTitle title="Weekly Pulse">
        <div className="flex flex-wrap items-start gap-gutter-md">
          {options.length > 1 && latest && <PulsePicker options={options} selected={latest.pulse_id} />}
          {can.runPreview(session.role) && <PreviewButton />}
        </div>
      </PageTitle>
      {list.error ? <LoadError code={list.error} /> : !latest || !detail ? (
        <Card><EmptyState icon={<Activity size={20} />} title="No pulse yet" hint="The first pulse appears after the first weekly run. A preview shows what it would say." /></Card>
      ) : detail.error ? <LoadError code={detail.error} /> : (
        <>
          <Card className="flex flex-wrap items-center gap-gutter-md">
            <Chip tone={s!.tone}>{s!.text}</Chip>
            <span className="text-body-md">Generated {fmtTime(latest.generated_at)}</span>
            <span className="text-body-md">{latest.word_count} of 250 words</span>
            <span className="text-body-md">Taxonomy version {latest.taxonomy_version ?? "—"}</span>
            {docUrl && <SourceLink href={docUrl}>{latest.doc_url ? "Open the Google Doc" : "Open the Google Doc (this pulse is not in it yet)"}</SourceLink>}
            {can.createEmailDraft(session.role) && <EmailDraftButton key={latest.pulse_id} pulseId={latest.pulse_id} created={latest.gmail_status === "created" || latest.gmail_status === "skipped"} />}
            {latest.status === "preview" && <span className="text-label-md text-light-on-surface-variant">A preview publishes nothing and consumes no support signal.</span>}
          </Card>
          {detail.data!.structure ? <Themes pulse={detail.data!} /> : (
            <Card>
              <h2 className="mb-gutter-sm font-title text-title-md">This week&apos;s pulse</h2>
              <p className="mb-gutter-sm text-label-md text-light-on-surface-variant">This pulse was stored before themes were kept as data, so only its text is shown.</p>
              <div className="whitespace-pre-wrap text-body-lg">{detail.data!.content}</div>
            </Card>
          )}
          <Card>
            <h2 className="mb-gutter-sm font-title text-title-md">Support signals</h2>
            {signals?.error ? <LoadError code={signals.error} /> : !signals?.data?.signals.length ? (
              <p className="text-body-md text-light-on-surface-variant">No support signal this week. One opens when the same question is asked 5 times in 7 days.</p>
            ) : (
              <ul className="flex flex-col gap-gutter-md">
                {signals.data.signals.map((g) => (
                  <li key={g.signal_id} className="flex flex-col gap-1">
                    <span className="flex flex-wrap items-center gap-gutter-sm">
                      <span className="font-mono text-mono-sm">{g.cluster_key}</span>
                      <span className="font-label tabular-nums">{g.count} questions</span>
                      <span className="text-body-md text-light-on-surface-variant">{fmtDay(g.window_start)} to {fmtDay(g.window_end)}</span>
                      {g.consumed && <Chip tone="green">Reported</Chip>}
                    </span>
                    <ul className="ml-gutter-md list-disc text-body-md text-light-on-surface-variant">
                      {g.questions.slice(0, 3).map((q) => <li key={q.question_id}><Link href={`/queue/${q.question_id}`} className="text-light-primary hover:underline">{q.text}</Link></li>)}
                    </ul>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </>
      )}
      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Run log</h2>
        {log.error ? <LoadError code={log.error} /> : !log.data!.items.length ? (
          <p className="text-body-md text-light-on-surface-variant">No weekly run has been recorded yet.</p>
        ) : (
          <ul className="flex flex-col gap-gutter-sm">
            {log.data!.items.map((r) => (
              <li key={r.run_id} className="flex flex-wrap items-center gap-gutter-sm text-body-md">
                <span className="tabular-nums text-light-on-surface-variant">{fmtTime(r.started_at)}</span>
                <Chip tone={r.status === "succeeded" ? "green" : r.status === "running" ? "blue" : "amber"}>{label(r.status)}</Chip>
                <span>{label(r.trigger)}</span>
                {r.summary?.outcome && <span>{label(r.summary.outcome)}</span>}
                {r.summary?.reason && <span className="text-light-on-surface-variant">{label(r.summary.reason)}</span>}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}

function Themes({ pulse }: { pulse: PulseDetail }) {
  const st = pulse.structure!;
  const window = `${fmtDate(st.window_start)} to ${fmtDate(st.window_end)}`;
  return (
    <>
      <Card className="flex flex-wrap items-center gap-gutter-md">
        <span className="text-body-md">Window <span className="font-label">{window}</span></span>
        <span className="text-body-md tabular-nums"><span className="font-label">{st.review_count}</span> reviews</span>
        {st.other_share !== null && (
          <span className="flex items-center gap-gutter-sm text-body-md" title="Share of reviews that fit no named theme">
            Other
            <span className="h-2 w-24 rounded-full bg-light-surface-container" role="img" aria-label={`Other share ${(st.other_share * 100).toFixed(0)} percent`}>
              <span className="block h-2 rounded-full bg-light-outline" style={{ width: `${Math.round(st.other_share * 100)}%` }} />
            </span>
            <span className="font-label tabular-nums">{(st.other_share * 100).toFixed(0)}%</span>
          </span>
        )}
      </Card>
      {st.taxonomy_note && <p role="status" className="rounded-md bg-light-info-container p-gutter-md text-light-on-info-container">{st.taxonomy_note}</p>}
      {st.quiet ? (
        <Card><p className="text-body-lg">{pulse.content}</p></Card>
      ) : (
        <ol className="grid gap-gutter-md lg:grid-cols-3" aria-label="Top themes">
          {st.themes.map((t) => (
            <li key={t.theme_id}>
              <Card className="flex h-full flex-col gap-gutter-sm">
                <div className="flex items-start justify-between gap-gutter-sm">
                  <h3 className="font-title text-title-md"><span className="mr-1 text-light-on-surface-variant">#{t.rank}</span>{t.label}</h3>
                </div>
                <ReviewList ids={t.review_ids} countLabel={`${t.count} review${t.count === 1 ? "" : "s"}${t.low_rated ? `, ${t.low_rated} low-rated` : ""}`} />
                <p className="text-label-sm text-light-on-surface-variant">{window}</p>
                <TrendBar trend={t.trend} status={st.trend_status} />
                {t.quote ? (
                  <figure className="border-l-4 border-light-outline-variant pl-gutter-md">
                    <blockquote className="text-body-md">&ldquo;{t.quote.text}&rdquo;</blockquote>
                    <figcaption className="mt-1 font-mono text-mono-sm text-light-on-surface-variant">
                      {t.quote.rating}/5 · review {t.quote.review_id.slice(0, 8)}
                    </figcaption>
                  </figure>
                ) : <p className="text-label-md text-light-on-surface-variant">No review was eligible to quote.</p>}
                {t.action && <p className="rounded bg-light-primary-container p-gutter-sm text-body-md text-light-on-primary-container"><span className="font-label">Action idea. </span>{t.action}</p>}
              </Card>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
