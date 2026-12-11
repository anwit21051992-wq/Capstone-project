import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// A cheap contract check (task 5.0): every backend path the frontend calls must exist in the backend's route list.
const ROOT = path.resolve(__dirname, "../..");
const routes = readFileSync(path.join(ROOT, "tests/unit/test_api.py"), "utf8");

const CALLED = [
  "/api/queue", "/api/drafts/{draft_id}", "/api/drafts/{draft_id}/approve", "/api/drafts/{draft_id}/edit",
  "/api/drafts/{draft_id}/reject", "/api/drafts/{draft_id}/refine", "/api/questions", "/api/questions/{question_id}",
  "/api/pulses", "/api/pulses/{pulse_id}", "/api/pulses/{pulse_id}/signals", "/api/pulses/preview", "/api/runs",
  "/api/sources", "/api/reviews", "/api/alerts", "/api/alerts/{alert_id}/ack", "/api/explainers", "/api/explainers/{explainer_id}/retire",
];

describe("contract with the backend", () => {
  it("only calls routes the backend documents", () => {
    for (const r of CALLED) expect(routes, r).toContain(`"${r}"`);
  });
});
