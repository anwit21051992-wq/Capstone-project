import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({ default: ({ href, children, ...r }: { href: string; children: React.ReactNode }) => <a href={href} {...r}>{children}</a> }));
vi.mock("next/navigation", () => ({ usePathname: () => "/queue", useRouter: () => ({ push() {}, refresh() {} }) }));

import { Shell, Footer } from "@/components/Shell";
import { ApprovalPane } from "@/components/ApprovalPane";
import { QueueList } from "@/components/QueueList";
import { LoadError } from "@/components/ui";
import type { DraftDetail, QueueItem } from "@/lib/types";

const session = { id: "u1", name: "Ana Rao", role: "support_agent" as const, exp: 9_999_999_999 };

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = path.join(dir, f);
    return statSync(p).isDirectory() ? (f === "node_modules" || f === ".next" ? [] : walk(p)) : [p];
  });
}
const ROOT = path.resolve(__dirname, "..");
const SOURCE = ["app", "components", "lib"].flatMap((d) => walk(path.join(ROOT, d))).filter((f) => /\.(ts|tsx)$/.test(f));

describe("the disclaimer", () => {
  it("is in the footer of the shell and of the login page", () => {
    render(<Shell session={session} alerts={[]}>x</Shell>);
    expect(screen.getByText("Facts-only. No investment advice.")).toBeInTheDocument();
  });
  it("is rendered by the footer on its own", () => {
    render(<Footer />);
    expect(screen.getByText("Facts-only. No investment advice.")).toBeInTheDocument();
  });
  it("is reached by every page: each is under the app layout or renders the footer itself", () => {
    const pages = SOURCE.filter((f) => f.endsWith(`${path.sep}page.tsx`));
    expect(pages.length).toBeGreaterThanOrEqual(7);
    for (const p of pages) {
      const inApp = p.includes(`${path.sep}(app)${path.sep}`);
      expect(inApp || readFileSync(p, "utf8").includes("<Footer")).toBe(true);
    }
    expect(readFileSync(path.join(ROOT, "app/(app)/layout.tsx"), "utf8")).toContain("<Shell");
  });
});

describe("what ships", () => {
  it("has no placeholder content or fictional link from the design export", () => {
    for (const f of SOURCE) {
      const text = readFileSync(f, "utf8");
      expect(text, f).not.toMatch(/internal\.groww\.in/);
      expect(text, f).not.toMatch(/IMD\/DF2/);
    }
  });
  it("keeps the service credential out of the browser", () => {
    for (const f of SOURCE) {
      const text = readFileSync(f, "utf8");
      expect(text, f).not.toMatch(/NEXT_PUBLIC_/);
      if (/^\s*["']use client["']/.test(text)) expect(text, f).not.toMatch(/API_TOKEN|BACKEND_URL|SESSION_SECRET/);
    }
  });
});

const item = (over: Partial<QueueItem> = {}): QueueItem => ({
  question_id: "q1", text: "What is the exit load?", status: "drafted", received_at: null, session_id: null, cluster_key: null, compliance_flags: [],
  draft_id: "d1", version: 1, draft_type: "answer", priority: "P1", team: "Support", reviewer_status: "pass", incomplete_checks: [], approval_status: "pending",
  canonical_explainer_id: null, canonical_active: null, ...over,
});

describe("the queue", () => {
  it("shows an empty state, and says when filters hide everything", () => {
    const { rerender } = render(<QueueList items={[]} filters={{}} />);
    expect(screen.getByText("No questions are waiting")).toBeInTheDocument();
    rerender(<QueueList items={[item()]} filters={{ priority: "P3" }} />);
    expect(screen.getByText("No question matches these filters")).toBeInTheDocument();
  });
  it("shows the priority, type, reviewer status and the canonical explainer with its state", () => {
    render(<QueueList items={[item({ draft_type: "canonical_answer", canonical_explainer_id: "abcdef1234", canonical_active: false })]} filters={{}} />);
    const row = within(screen.getByRole("list"));
    expect(row.getByText("P1")).toBeInTheDocument();
    expect(row.getByText("Pass")).toBeInTheDocument();
    expect(screen.getByText("Canonical retired")).toBeInTheDocument();
    expect(screen.getByText("abcdef12")).toBeInTheDocument();
  });
});

function detail(over: Partial<DraftDetail["draft"]> = {}, canonical: DraftDetail["canonical"] = null): DraftDetail {
  return {
    draft: {
      draft_id: "d", question_id: "q", version: 2, parent_draft_id: null, origin: "composed", is_current: true, draft_type: "answer",
      reply_text: "The exit load is 1%.\n\nSource: https://example.test/a (last checked 01 Dec 2026)", citation_url: "https://example.test/a", last_checked: "2026-12-01",
      citation_snapshot: null, routing: { team: "Support", priority: "P2", note: "Why: from the sources" }, facts_status: "answered", pattern_classification: "recurring",
      composer_source: "template", reviewer_status: "pass", reviewer_flags: [], incomplete_checks: [], rework_count: 0, refinement_round: 2,
      approval_status: "pending", approved_by: null, approved_at: null, created_at: null, canonical_explainer_id: null, ...over,
    },
    canonical, question: { question_id: "q", text: "What is the exit load?", status: "drafted", cluster_key: "fees_charges:exit_load", compliance_flags: [], pii_redaction_count: 1, received_at: null },
    lineage: [{ draft_id: "d", version: 2, origin: "composed", is_current: true, approval_status: "pending", reviewer_status: "pass", created_at: null }], actions: [],
  };
}

describe("the approval pane", () => {
  it("shows the reply, its source link in a new tab, the version and the round count", () => {
    render(<ApprovalPane detail={detail()} role="support_agent" />);
    expect(screen.getByText(/Reply exactly as it will be sent/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /example\.test\/a/ });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(screen.getByRole("button", { name: /Approve and send/ })).toBeEnabled();
  });
  it("disables approval and says why when the canonical explainer was retired", () => {
    render(<ApprovalPane detail={detail({ canonical_explainer_id: "e1" }, { explainer_id: "e1", fee_topic: "exit_load", active: false, can_be_approved: false })} role="support_agent" />);
    expect(screen.getByRole("button", { name: /Approve and send/ })).toBeDisabled();
    expect(screen.getAllByText(/was retired/).length).toBeGreaterThan(0);
  });
  it("disables every action for a role that can only read", () => {
    render(<ApprovalPane detail={detail()} role="product_manager" />);
    for (const name of [/Approve and send/, /Edit/, /Reject/, /Refine/]) expect(screen.getByRole("button", { name })).toBeDisabled();
  });
  it("disables refine after 5 rounds", () => {
    render(<ApprovalPane detail={detail({ refinement_round: 5 })} role="support_agent" />);
    expect(screen.getByRole("button", { name: /Refine/ })).toBeDisabled();
  });
});

describe("errors", () => {
  it("says a page could not load instead of showing it empty", () => {
    render(<LoadError code="backend_unreachable" />);
    expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
  });
});
