// Why a draft cannot be approved, decided in one place so the button, its reason and the tests agree.
import type { DraftDetail } from "./types";
import type { Role } from "./session";
import { can } from "./access";

export const MAX_ROUNDS = 5;
export const REJECT_REASONS = [
  { code: "wrong_answer", label: "Wrong answer" },
  { code: "not_needed", label: "Not needed" },
  { code: "needs_escalation", label: "Needs escalation" },
  { code: "other", label: "Other" },
] as const;

/** Whether this person may edit or reject at all (a failed check does not stop either). */
export function actBlock(d: DraftDetail, role: Role): string | null {
  if (!can.actOnDrafts(role)) return "Your role can read drafts but not act on them.";
  if (d.draft.approval_status !== "pending") return `This draft is already ${d.draft.approval_status}.`;
  return null;
}

export function approveBlock(d: DraftDetail, role: Role): string | null {
  const draft = d.draft;
  if (!can.actOnDrafts(role)) return "Your role can read drafts but not act on them.";
  if (draft.approval_status !== "pending") return `This draft is already ${draft.approval_status}.`;
  if (!draft.reply_text.trim()) return "There is no reply text. Edit the reply or reject the question.";
  if (draft.reviewer_status === "hard_fail" || draft.reviewer_status === "flagged") {
    const why = draft.reviewer_flags.length ? ` (${draft.reviewer_flags.join(", ")})` : "";
    return `A check failed${why}. Edit the reply or refine it.`;
  }
  if (d.canonical && !d.canonical.can_be_approved) {
    return "The canonical explainer this reply uses was retired. Edit the reply or refine it.";
  }
  return null;
}

export function refineBlock(d: DraftDetail, role: Role): string | null {
  if (!can.actOnDrafts(role)) return "Your role can read drafts but not act on them.";
  if (d.draft.refinement_round >= MAX_ROUNDS) return `All ${MAX_ROUNDS} refinement rounds are used. Edit the reply by hand or escalate.`;
  return null;
}

/** The same limits the backend checks, shown while typing: at most 3 sentences, one source link. */
export function editChecks(text: string) {
  const sentences = text.split(/(?<=[.!?])\s+|\n+/).map((s) => s.trim()).filter((s) => s && !/^Sources?:/i.test(s)).length;
  const links = (text.match(/https?:\/\/\S+/g) ?? []).length;
  return { sentences, links, sentencesOk: sentences <= 3, linksOk: links >= 1 };
}
