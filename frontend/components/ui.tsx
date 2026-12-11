import type { ReactNode } from "react";
import { AlertTriangle, Check, CheckCircle2, ExternalLink, Info, Link2, XCircle } from "./icons";
import { label } from "@/lib/format";

export const DISCLAIMER = "Facts-only. No investment advice.";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

const TONES = {
  green: "bg-light-success-container text-light-on-success-container",
  amber: "bg-light-warning-container text-light-on-warning-container",
  red: "bg-light-error-container text-light-on-error-container",
  blue: "bg-light-info-container text-light-on-info-container",
  grey: "bg-light-secondary-container text-light-on-secondary-container",
  teal: "bg-light-primary-container text-light-on-primary-container",
} as const;
export type Tone = keyof typeof TONES;

/** A status is always an icon plus a word, never colour alone. */
export function Chip({ tone = "grey", icon, children }: { tone?: Tone; icon?: ReactNode; children: ReactNode }) {
  return (
    <span className={cx("inline-flex items-center gap-1 rounded-sm px-1.5 py-0.5 font-label text-label-sm", TONES[tone])}>
      {icon}
      {children}
    </span>
  );
}

export function PriorityChip({ priority }: { priority: string | null }) {
  const tone: Tone = priority === "P1" ? "red" : priority === "P2" ? "amber" : "grey";
  return <Chip tone={tone}>{priority ?? "P—"}</Chip>;
}

export function ReviewerChip({ status }: { status: string | null }) {
  if (status === "pass") return <Chip tone="green" icon={<CheckCircle2 size={12} aria-hidden />}>Pass</Chip>;
  if (status === "hard_fail") return <Chip tone="red" icon={<XCircle size={12} aria-hidden />}>Failed</Chip>;
  if (status === "flagged") return <Chip tone="amber" icon={<AlertTriangle size={12} aria-hidden />}>Flagged</Chip>;
  return <Chip tone="grey" icon={<Info size={12} aria-hidden />}>Not reviewed</Chip>;
}

export function DraftTypeTag({ type }: { type: string | null }) {
  const tone: Tone = type === "canonical_answer" ? "teal" : type === "needs_human" || type === "refusal" ? "amber" : "grey";
  return <Chip tone={tone}>{type === "canonical_answer" ? "Canonical answer" : label(type)}</Chip>;
}

export function CanonicalBadge({ id, active }: { id: string; active: boolean | null }) {
  return (
    <span className="inline-flex items-center gap-1">
      <Chip tone={active === false ? "red" : "teal"} icon={<Link2 size={12} aria-hidden />}>
        {active === false ? "Canonical retired" : "Canonical"}
      </Chip>
      <span className="font-mono text-mono-sm text-light-on-surface-variant">{id.slice(0, 8)}</span>
    </span>
  );
}

/** Every source link opens in a new tab and says where it goes. */
export function SourceLink({ href, children }: { href: string; children?: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 break-all font-mono text-mono-sm text-light-primary hover:underline">
      {children ?? href}
      <ExternalLink size={12} aria-hidden />
    </a>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cx("rounded-md border border-light-outline-variant bg-light-surface-container-lowest p-gutter-md", className)}>{children}</section>;
}

export function EmptyState({ icon, title, hint }: { icon: ReactNode; title: string; hint?: string }) {
  return (
    <div role="status" className="flex flex-col items-center gap-gutter-sm px-gutter-lg py-section text-center text-light-on-surface-variant">
      <span className="flex h-10 w-10 items-center justify-center rounded-full bg-light-secondary-container" aria-hidden>{icon}</span>
      <p className="font-title text-title-md text-light-on-surface">{title}</p>
      {hint && <p className="max-w-sm text-body-md">{hint}</p>}
    </div>
  );
}

/** The page could not load: said plainly, never shown as an empty list that looks like "nothing to do". */
export function LoadError({ code }: { code: string }) {
  return (
    <div role="alert" className="flex items-start gap-gutter-sm rounded-md border border-light-outline-variant bg-light-error-container p-gutter-md text-light-on-error-container">
      <AlertTriangle size={18} aria-hidden />
      <div>
        <p className="font-label text-label-lg">This could not be loaded.</p>
        <p className="text-body-md">
          {code === "unauthorized" ? "The server rejected this app's credential." : code === "backend_unreachable" ? "The server could not be reached." : `The server answered with ${code}.`} Try again in a moment.
        </p>
      </div>
    </div>
  );
}

export function PageTitle({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-gutter-md">
      <h1 className="font-headline text-headline-lg text-light-on-surface">{title}</h1>
      {children}
    </div>
  );
}

export function Done({ children }: { children: ReactNode }) {
  return (
    <div role="status" className="flex items-center gap-gutter-sm rounded-md bg-light-success-container p-gutter-md text-light-on-success-container">
      <Check size={16} aria-hidden />
      {children}
    </div>
  );
}
