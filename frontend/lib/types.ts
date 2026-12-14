// The shapes the backend returns (arch §10.4). Kept by hand next to the API; the CI contract check (task 5.0)
// compares the endpoints these describe with the backend's route list.

export type DraftType = "answer" | "canonical_answer" | "refusal" | "performance_redirect" | "clarify" | "not_covered" | "needs_human";
export type ReviewerStatus = "pass" | "flagged" | "hard_fail" | string | null;

export interface QueueItem {
  question_id: string;
  text: string;
  status: string;
  received_at: string | null;
  session_id: string | null;
  cluster_key: string | null;
  compliance_flags: string[];
  draft_id: string | null;
  version: number | null;
  draft_type: DraftType | null;
  priority: "P1" | "P2" | "P3" | null;
  team: string | null;
  reviewer_status: ReviewerStatus;
  incomplete_checks: string[];
  approval_status: string | null;
  canonical_explainer_id: string | null;
  canonical_active: boolean | null;
}

export interface Draft {
  draft_id: string;
  question_id: string;
  version: number;
  parent_draft_id: string | null;
  origin: string;
  is_current: boolean;
  draft_type: DraftType;
  reply_text: string;
  citation_url: string | null;
  last_checked: string | null;
  citation_snapshot: { source_links?: string[] } | null;
  routing: { team: string | null; priority: string | null; note: string | null };
  facts_status: string | null;
  pattern_classification: string | null;
  composer_source: string | null;
  reviewer_status: ReviewerStatus;
  reviewer_flags: string[];
  incomplete_checks: string[];
  rework_count: number;
  refinement_round: number;
  approval_status: string;
  approved_by: string | null;
  approved_at: string | null;
  created_at: string | null;
  canonical_explainer_id: string | null;
}

export interface DraftDetail {
  draft: Draft;
  canonical: { explainer_id: string; fee_topic: string | null; active: boolean; can_be_approved: boolean } | null;
  question: {
    question_id: string;
    text: string;
    status: string;
    cluster_key: string | null;
    compliance_flags: string[];
    pii_redaction_count: number;
    received_at: string | null;
  };
  lineage: { draft_id: string; version: number; origin: string; is_current: boolean; approval_status: string; reviewer_status: ReviewerStatus; created_at: string | null }[];
  actions: { action: string; actor: string; detail: string | null; round: number | null; draft_id: string | null; acted_at: string | null }[];
}

export interface Pulse {
  pulse_id: string;
  status: "preview" | "validated" | "published" | "partially_published" | string;
  taxonomy_version: number | null;
  word_count: number;
  doc_url: string | null;
  docs_status: string | null;
  gmail_status: string | null;
  generated_at: string | null;
  published_at: string | null;
  window_start?: string | null;
  window_end?: string | null;
}
export interface ThemeTrend {
  share: number;
  previous_share: number | null;
  previous_count: number | null;
  delta_points: number | null;
  direction: "new" | "up" | "down" | "flat" | null;
}
export interface PulseTheme {
  rank: number;
  theme_id: string;
  label: string;
  count: number;
  low_rated: number;
  review_ids: string[];
  quote: { review_id: string; text: string; rating: number } | null;
  action: string | null;
  trend: ThemeTrend | null;
}
export interface PulseStructure {
  quiet: string | null;
  window_start: string;
  window_end: string;
  review_count: number;
  first_review_date: string | null;
  last_review_date: string | null;
  taxonomy_version: number;
  taxonomy_note: string | null;
  trend_status: "baseline" | "compared" | "not_comparable" | null;
  other_share: number | null;
  themes: PulseTheme[];
  support_signals: { signal_id: string | null; cluster_key: string; count: number; window_start: string; window_end: string }[];
}
export interface PulseDetail extends Pulse {
  content: string;
  trend: Record<string, unknown> | null;
  /** null for a pulse stored before the structure existed: the page then shows the text only. */
  structure: PulseStructure | null;
}
export interface ReviewRef {
  review_id: string;
  rating: number;
  review_date: string;
  text: string;
}
export interface Signal {
  signal_id: string;
  cluster_key: string;
  count: number;
  window_start: string;
  window_end: string;
  consumed: boolean;
  taxonomy_version: number;
  total_questions: number;
  questions: { question_id: string; text: string; received_at: string | null }[];
}
export interface Run {
  run_id: string;
  pipeline: string;
  trigger: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  summary: { outcome?: string; reason?: string | null; steps?: { step: string; status: string; seconds?: number }[] } | null;
}
export interface Source {
  scheme_id: string;
  name: string;
  url: string;
  document_type: string;
  domain: string;
  active: boolean;
  topics: string[];
  expected_absent?: string[];
  last_checked: string | null;
  age_days: number | null;
  freshness: "fresh" | "stale" | "unknown";
}
export interface Alert {
  alert_id: string;
  run_id: string | null;
  severity: "info" | "warning" | "error" | string;
  code: string;
  message: string;
  raised_at: string | null;
  acknowledged_at: string | null;
}
export interface Explainer {
  explainer_id: string;
  fee_topic: string;
  content: string;
  source_links: string[];
  last_checked: string;
  active: boolean;
  published_at: string | null;
  retired_at: string | null;
  offered_count: number;
  reuse_count: number;
  pending_drafts?: number;
}
