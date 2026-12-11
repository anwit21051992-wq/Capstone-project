import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReviewList } from "@/components/ReviewList";
import { TrendBar } from "@/components/TrendBar";

afterEach(() => vi.restoreAllMocks());

describe("a count opens the reviews behind it", () => {
  it("loads nothing until it is opened, then shows each redacted review with its id, rating and date", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ items: [{ review_id: "abcdef123456", rating: 1, review_date: "2026-12-01", text: "Charges are too high" }] }), { status: 200 }),
    );
    render(<ReviewList ids={["abcdef123456", "other"]} countLabel="2 reviews" />);
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "2 reviews" }));
    await waitFor(() => expect(screen.getByText("Charges are too high")).toBeInTheDocument());
    expect(screen.getByText("abcdef12")).toBeInTheDocument();
    expect(screen.getByText("1/5")).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/reviews?ids=abcdef123456%2Cother");
  });
  it("does not fetch again when closed and reopened", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ items: [] }), { status: 200 }));
    render(<ReviewList ids={["a"]} countLabel="1 review" />);
    const b = screen.getByRole("button", { name: "1 review" });
    fireEvent.click(b);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    fireEvent.click(b);
    fireEvent.click(b);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("says so when the reviews cannot be loaded", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ error: "x" }), { status: 500 }));
    render(<ReviewList ids={["a"]} countLabel="1 review" />);
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded"));
  });
});

describe("week on week", () => {
  const trend = { share: 0.2, previous_share: 0.1, previous_count: 5, delta_points: 10, direction: "up" as const };
  it("shows the direction, the points and both shares", () => {
    render(<TrendBar trend={trend} status="compared" />);
    expect(screen.getByText(/Up \+10\.0 pts/)).toBeInTheDocument();
    expect(screen.getByText(/10\.0% then, 20\.0% now/)).toBeInTheDocument();
  });
  it("says a baseline has nothing to compare, and a changed taxonomy is not comparable", () => {
    const { rerender } = render(<TrendBar trend={null} status="baseline" />);
    expect(screen.getByText(/Baseline/)).toBeInTheDocument();
    rerender(<TrendBar trend={trend} status="not_comparable" />);
    expect(screen.getByText(/not comparable/)).toBeInTheDocument();
  });
  it("marks a theme with no earlier week as new", () => {
    render(<TrendBar trend={{ share: 0.1, previous_share: null, previous_count: null, delta_points: null, direction: "new" }} status="compared" />);
    expect(screen.getByText("New this week")).toBeInTheDocument();
  });
});
