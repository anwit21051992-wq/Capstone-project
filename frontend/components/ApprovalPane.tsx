"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { AlertTriangle, Check, Loader2, Pencil, RefreshCw, X } from "./icons";
import { CanonicalBadge, Card, Chip, Done, DraftTypeTag, PriorityChip, ReviewerChip, SourceLink } from "./ui";
import { MAX_ROUNDS, REJECT_REASONS, actBlock, approveBlock, editChecks, refineBlock } from "@/lib/approval";
import { explain, send, ClientError } from "@/lib/client";
import { fmtDate, fmtTime, label } from "@/lib/format";
import type { Role } from "@/lib/session";
import type { DraftDetail } from "@/lib/types";

type Mode = "view" | "edit" | "reject" | "refine";

export function ApprovalPane({ detail, role }: { detail: DraftDetail; role: Role }) {
  const router = useRouter();
  const { draft, question, canonical, lineage, actions } = detail;
  const [mode, setMode] = useState<Mode>("view");
  const [text, setText] = useState(draft.reply_text);
  const [reason, setReason] = useState<string>("wrong_answer");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ code: string; text: string } | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const blocked = approveBlock(detail, role);
  const refineBlocked = refineBlock(detail, role);
  const acted = actBlock(detail, role);
  const links = draft.citation_snapshot?.source_links?.length ? draft.citation_snapshot.source_links : draft.citation_url ? [draft.citation_url] : [];
  const checks = editChecks(text);
  const stale = error?.code === "stale_version" || error?.code === "already_actioned";

  async function act(verb: string, body: Record<string, unknown>, after: () => void) {
    setBusy(true);
    setError(null);
    try {
      await send("POST", `drafts/${draft.draft_id}/${verb}`, { version: draft.version, ...body });
      after();
    } catch (e) {
      setError({ code: e instanceof ClientError ? e.code : "error", text: explain(e) });
    }
    setBusy(false);
  }

  if (done) {
    return (
      <Card className="flex flex-col gap-gutter-md">
        <Done>{done}</Done>
        <button type="button" onClick={() => router.push("/queue")} className="w-fit rounded border border-light-outline-variant px-gutter-md py-1.5 font-label text-label-md hover:bg-light-surface-container-low">Back to the queue</button>
      </Card>
    );
  }

  return (
    <div className="flex flex-col gap-gutter-md">
      <Card>
        <div className="mb-gutter-sm flex flex-wrap items-center gap-gutter-sm">
          <PriorityChip priority={draft.routing.priority} />
          <DraftTypeTag type={draft.draft_type} />
          <ReviewerChip status={draft.reviewer_status} />
          <Chip tone="grey">Version {draft.version}</Chip>
        </div>
        <h2 className="font-label text-label-md text-light-on-surface-variant">Customer question (personal details removed)</h2>
        <blockquote className="mt-1 border-l-4 border-light-outline-variant pl-gutter-md text-body-lg">{question.text}</blockquote>
        <p className="mt-1 text-label-md text-light-on-surface-variant">{question.pii_redaction_count} personal detail{question.pii_redaction_count === 1 ? "" : "s"} removed</p>
      </Card>

      {stale && (
        <div role="alert" className="flex items-center gap-gutter-sm rounded-md bg-light-warning-container p-gutter-md text-light-on-warning-container">
          <AlertTriangle size={16} aria-hidden /><span className="flex-1">{error!.text}</span>
          <button type="button" onClick={() => router.refresh()} className="inline-flex items-center gap-1 rounded border border-current px-gutter-sm py-1 font-label text-label-md"><RefreshCw size={14} aria-hidden />Reload</button>
        </div>
      )}

      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Reply exactly as it will be sent</h2>
        {mode === "edit" ? (
          <div className="flex flex-col gap-gutter-sm">
            <label className="font-label text-label-md" htmlFor="edit-reply">Edit the reply</label>
            <textarea id="edit-reply" value={text} onChange={(e) => setText(e.target.value)} rows={8} maxLength={2000} className="rounded border border-light-outline-variant p-gutter-sm text-body-md" />
            <ul className="flex flex-wrap gap-gutter-sm" aria-label="Checks while you edit">
              <li><Chip tone={checks.sentencesOk ? "green" : "red"} icon={checks.sentencesOk ? <Check size={12} aria-hidden /> : <X size={12} aria-hidden />}>{checks.sentences} of 3 sentences</Chip></li>
              <li><Chip tone={checks.linksOk ? "green" : "red"} icon={checks.linksOk ? <Check size={12} aria-hidden /> : <X size={12} aria-hidden />}>{checks.links} source link{checks.links === 1 ? "" : "s"}</Chip></li>
            </ul>
            <p className="text-label-md text-light-on-surface-variant">Every check runs again on the server. A version that fails is saved but cannot be approved.</p>
          </div>
        ) : (
          <>
            <div className="whitespace-pre-wrap rounded border border-light-outline-variant bg-light-background p-gutter-md text-body-lg">{draft.reply_text || "(no reply text)"}</div>
            {links.length > 0 && (
              <ul className="mt-gutter-sm flex flex-col gap-1" aria-label="Sources cited">
                {links.map((l) => <li key={l}><SourceLink href={l} /></li>)}
                <li className="text-label-md text-light-on-surface-variant">Last checked {fmtDate(draft.last_checked)}</li>
              </ul>
            )}
          </>
        )}
      </Card>

      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Why this draft</h2>
        <dl className="grid gap-gutter-sm text-body-md sm:grid-cols-[10rem_1fr]">
          <dt className="text-light-on-surface-variant">Routing</dt>
          <dd><span className="font-label">{draft.routing.team ?? "No team"}</span>{draft.routing.note && <pre className="mt-1 whitespace-pre-wrap font-body text-body-md text-light-on-surface-variant">{draft.routing.note}</pre>}</dd>
          <dt className="text-light-on-surface-variant">Pattern</dt><dd>{label(draft.pattern_classification)}{question.cluster_key && <span className="ml-2 font-mono text-mono-sm">{question.cluster_key}</span>}</dd>
          <dt className="text-light-on-surface-variant">Facts</dt><dd>{label(draft.facts_status)}</dd>
          <dt className="text-light-on-surface-variant">Reviewer</dt>
          <dd className="flex flex-wrap items-center gap-gutter-sm"><ReviewerChip status={draft.reviewer_status} />{draft.reviewer_flags.map((f) => <Chip key={f} tone="red">{label(f)}</Chip>)}{draft.incomplete_checks.map((f) => <Chip key={f} tone="amber">{label(f)} not run</Chip>)}</dd>
          <dt className="text-light-on-surface-variant">Canonical explainer</dt>
          <dd>{canonical ? <span className="flex flex-wrap items-center gap-gutter-sm"><CanonicalBadge id={canonical.explainer_id} active={canonical.active} /><span className="font-mono text-mono-sm">{canonical.explainer_id}</span>{canonical.fee_topic && <span>({label(canonical.fee_topic)})</span>}</span> : "None used"}</dd>
        </dl>
      </Card>

      <Card>
        <h2 className="mb-gutter-sm font-title text-title-md">Version history</h2>
        <ol className="flex flex-col gap-gutter-sm">
          {lineage.map((l) => (
            <li key={l.draft_id} className="flex flex-wrap items-center gap-gutter-sm text-body-md">
              <span className="font-label">v{l.version}</span><span>{label(l.origin)}</span>
              <Chip tone={l.is_current ? "teal" : "grey"}>{l.is_current ? "Current" : label(l.approval_status)}</Chip>
              <span className="text-light-on-surface-variant">{fmtTime(l.created_at)}</span>
            </li>
          ))}
        </ol>
        {actions.length > 0 && (
          <ul className="mt-gutter-md flex flex-col gap-1 border-t border-light-outline-variant pt-gutter-sm text-label-md text-light-on-surface-variant">
            {actions.map((a, i) => <li key={i}>{fmtTime(a.acted_at)}: {a.actor} {a.action}{a.round ? ` (round ${a.round})` : ""}</li>)}
          </ul>
        )}
      </Card>

      {error && !stale && <p role="alert" className="flex items-center gap-gutter-sm rounded-md bg-light-error-container p-gutter-md text-light-on-error-container"><AlertTriangle size={16} aria-hidden />{error.text}</p>}

      {mode === "reject" && (
        <Card>
          <fieldset className="flex flex-col gap-gutter-sm"><legend className="font-title text-title-md">Why reject this?</legend>
            {REJECT_REASONS.map((r) => (
              <label key={r.code} className="flex items-center gap-gutter-sm"><input type="radio" name="reason" value={r.code} checked={reason === r.code} onChange={() => setReason(r.code)} />{r.label}</label>
            ))}
          </fieldset>
        </Card>
      )}
      {mode === "refine" && (
        <Card>
          <label htmlFor="feedback" className="font-title text-title-md">What should change?</label>
          <textarea id="feedback" value={feedback} onChange={(e) => setFeedback(e.target.value)} rows={3} maxLength={2000} className="mt-gutter-sm w-full rounded border border-light-outline-variant p-gutter-sm text-body-md" />
          <p className="mt-1 text-label-md text-light-on-surface-variant">Round {draft.refinement_round + 1} of {MAX_ROUNDS}. The Controller decides which checks run again; each round is logged above.</p>
        </Card>
      )}

      <div className="sticky bottom-0 -mx-gutter-xs flex flex-col gap-gutter-sm rounded-md border border-light-outline-variant bg-light-surface-container-lowest p-gutter-md">
        {blocked && mode === "view" && <p className="flex items-start gap-gutter-sm font-label text-label-md text-light-on-warning-container"><AlertTriangle size={16} aria-hidden />Approval is off: {blocked}</p>}
        <div className="flex flex-wrap items-center gap-gutter-sm">
          {mode === "view" && (
            <>
              <button type="button" disabled={!!blocked || busy} aria-describedby={blocked ? "why" : undefined}
                onClick={() => act("approve", {}, () => setDone("Approved. One reply sent."))}
                className="inline-flex min-h-[40px] items-center gap-gutter-sm rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:cursor-not-allowed disabled:opacity-50">
                {busy ? <Loader2 size={16} className="animate-spin" aria-hidden /> : <Check size={16} aria-hidden />}Approve and send
              </button>
              <button type="button" disabled={!!acted || busy} onClick={() => { setText(draft.reply_text); setMode("edit"); }} className="inline-flex min-h-[40px] items-center gap-1 rounded border border-light-outline-variant px-gutter-md font-label text-label-md hover:bg-light-surface-container-low disabled:opacity-50"><Pencil size={14} aria-hidden />Edit</button>
              <button type="button" disabled={!!acted || busy} onClick={() => setMode("reject")} className="inline-flex min-h-[40px] items-center gap-1 rounded border border-light-outline-variant px-gutter-md font-label text-label-md hover:bg-light-surface-container-low disabled:opacity-50"><X size={14} aria-hidden />Reject</button>
              <button type="button" disabled={!!refineBlocked || busy} title={refineBlocked ?? undefined} onClick={() => setMode("refine")} className="inline-flex min-h-[40px] items-center gap-1 rounded border border-light-outline-variant px-gutter-md font-label text-label-md hover:bg-light-surface-container-low disabled:opacity-50"><RefreshCw size={14} aria-hidden />Refine</button>
              <span id="why" className="sr-only">{blocked}</span>
            </>
          )}
          {mode === "edit" && <button type="button" disabled={busy || !text.trim()} onClick={() => act("edit", { text }, () => { setMode("view"); router.refresh(); })} className="min-h-[40px] rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:opacity-50">Save as a new version</button>}
          {mode === "reject" && <button type="button" disabled={busy} onClick={() => act("reject", { reason_code: reason }, () => setDone("Rejected. Nothing was sent."))} className="min-h-[40px] rounded bg-light-error px-gutter-md font-label text-label-lg text-light-on-error disabled:opacity-50">Reject this draft</button>}
          {mode === "refine" && <button type="button" disabled={busy || !feedback.trim()} onClick={() => act("refine", { feedback }, () => { setMode("view"); setFeedback(""); router.refresh(); })} className="min-h-[40px] rounded bg-light-primary px-gutter-md font-label text-label-lg text-light-on-primary disabled:opacity-50">Send for another round</button>}
          {mode !== "view" && <button type="button" onClick={() => { setMode("view"); setError(null); }} className="min-h-[40px] rounded border border-light-outline-variant px-gutter-md font-label text-label-md">Cancel</button>}
        </div>
      </div>
    </div>
  );
}
