import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  sources: async () => ({
    error: null,
    data: {
      count: 3, stale_after_days: 8,
      items: [
        { scheme_id: "a", name: "Fresh page", url: "https://groww.in/a", document_type: "scheme_page", domain: "d", active: true, topics: [], last_checked: "2026-12-10", age_days: 2, freshness: "fresh" },
        { scheme_id: "b", name: "Old page", url: "https://groww.in/b", document_type: "help_article", domain: "d", active: true, topics: [], last_checked: "2026-11-02", age_days: 40, freshness: "stale" },
        { scheme_id: "c", name: "New page", url: "https://groww.in/c", document_type: "help_article", domain: "d", active: true, topics: [], last_checked: null, age_days: null, freshness: "unknown" },
      ],
    },
  }),
  currentSession: async () => ({ id: "demo", name: "Demo User", role: "admin", exp: 0 }),
  openSignals: async () => ({ error: null, data: { count: 2, signals: [{ count: 5 }, { count: 6 }] } }),
  queue: async () => ({ error: null, data: { count: 3, items: [{ priority: "P1" }, { priority: "P2" }, { priority: "P1" }] } }),
  pulses: async () => ({ error: null, data: { items: [] } }),
}));
vi.mock("@/components/QuestionForm", () => ({ QuestionForm: () => null }));

describe("sources show when each page was last checked", () => {
  it("shows the date and a freshness chip, and says so when a page was never ingested", async () => {
    const { default: Page } = await import("@/app/(app)/sources/page");
    render(await Page({ searchParams: Promise.resolve({}) }));
    expect(screen.getByText("Fresh")).toBeInTheDocument();
    expect(screen.getByText("Stale, 40 days")).toBeInTheDocument();
    expect(screen.getByText("Not ingested yet")).toBeInTheDocument();
    expect(screen.getByText("Never")).toBeInTheDocument();
  });
});

describe("home follows the mock", () => {
  it("welcomes the user and shows both summary cards with their counts and links", async () => {
    const { default: Home } = await import("@/app/(app)/page");
    render(await Home());
    expect(screen.getByRole("heading", { name: "Welcome back, Demo User" })).toBeInTheDocument();
    expect(screen.getByText(/Waiting for review:/)).toBeInTheDocument();
    expect(screen.getByText("2 P1 urgent")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Queue →" })).toHaveAttribute("href", "/queue");
    expect(screen.getByText(/Open support signals:/)).toBeInTheDocument();
    expect(screen.getByText("11 linked questions")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View Pulse →" })).toHaveAttribute("href", "/pulse");
  });
});
