import { describe, expect, it } from "vitest";
import { ago, ageDays, fmtDate, label } from "@/lib/format";

describe("format", () => {
  it("shows dates in IST and treats a bare timestamp as UTC", () => {
    expect(fmtDate("2026-11-20")).toBe("20 Nov 2026");
    expect(fmtDate("2026-12-10T20:00:00")).toBe("11 Dec 2026"); // 20:00 UTC is 01:30 IST the next day
    expect(fmtDate(null)).toBe("—");
  });
  it("says how long ago", () => {
    const now = Date.parse("2026-12-11T12:00:00Z");
    expect(ago("2026-12-11T11:48:00Z", now)).toBe("12 min ago");
    expect(ago("2026-12-11T09:00:00Z", now)).toBe("3 h ago");
    expect(ageDays("2026-12-01", now)).toBe(10);
  });
  it("labels codes", () => expect(label("canonical_answer")).toBe("Canonical answer"));
});
