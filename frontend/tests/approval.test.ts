import { describe, expect, it } from "vitest";
import { actBlock, approveBlock, editChecks, refineBlock } from "@/lib/approval";
import type { DraftDetail } from "@/lib/types";

function detail(over: Partial<DraftDetail["draft"]> = {}, canonical: DraftDetail["canonical"] = null): DraftDetail {
  return {
    draft: {
      draft_id: "d", question_id: "q", version: 1, parent_draft_id: null, origin: "composed", is_current: true, draft_type: "answer",
      reply_text: "The exit load is 1%.\n\nSource: https://example.test/a (last checked 01 Dec 2026)", citation_url: "https://example.test/a", last_checked: "2026-12-01",
      citation_snapshot: null, routing: { team: "Support", priority: "P2", note: null }, facts_status: "answered", pattern_classification: "recurring",
      composer_source: "template", reviewer_status: "pass", reviewer_flags: [], incomplete_checks: [], rework_count: 0, refinement_round: 0,
      approval_status: "pending", approved_by: null, approved_at: null, created_at: null, canonical_explainer_id: null, ...over,
    },
    canonical, question: { question_id: "q", text: "t", status: "drafted", cluster_key: null, compliance_flags: [], pii_redaction_count: 0, received_at: null },
    lineage: [], actions: [],
  };
}

describe("approval rules", () => {
  it("allows a clean pending draft for a support agent", () => expect(approveBlock(detail(), "support_agent")).toBeNull());
  it("explains each block", () => {
    expect(approveBlock(detail(), "product_manager")).toMatch(/role/);
    expect(approveBlock(detail({ approval_status: "approved" }), "admin")).toMatch(/already approved/);
    expect(approveBlock(detail({ reply_text: "  " }), "admin")).toMatch(/no reply text/);
    expect(approveBlock(detail({ reviewer_status: "hard_fail", reviewer_flags: ["bad_citation"] }), "admin")).toMatch(/bad_citation/);
    expect(approveBlock(detail({}, { explainer_id: "e", fee_topic: "exit_load", active: false, can_be_approved: false }), "admin")).toMatch(/retired/);
  });
  it("lets a person edit or reject a draft whose checks failed, but not one already actioned", () => {
    expect(actBlock(detail({ reviewer_status: "hard_fail" }), "support_agent")).toBeNull();
    expect(actBlock(detail({ approval_status: "rejected" }), "support_agent")).toMatch(/already/);
  });
  it("stops refining after 5 rounds", () => {
    expect(refineBlock(detail({ refinement_round: 4 }), "admin")).toBeNull();
    expect(refineBlock(detail({ refinement_round: 5 }), "admin")).toMatch(/5 refinement rounds/);
  });
  it("counts sentences and links while editing", () => {
    expect(editChecks("One. Two. Three.\n\nSource: https://a.test/x")).toMatchObject({ sentences: 3, links: 1, sentencesOk: true, linksOk: true });
    expect(editChecks("One. Two. Three. Four.")).toMatchObject({ sentencesOk: false, linksOk: false });
  });
});
