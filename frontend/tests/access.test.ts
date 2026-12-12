import { describe, expect, it } from "vitest";
import { pathAllowed, roleMayCall } from "@/lib/access";

describe("roles", () => {
  it("lets only an admin retire an explainer", () => {
    expect(roleMayCall("admin", "POST", "explainers/e1/retire")).toBe(true);
    expect(roleMayCall("support_agent", "POST", "explainers/e1/retire")).toBe(false);
    expect(roleMayCall("product_manager", "POST", "explainers/e1/retire")).toBe(false);
  });
  it("lets a product manager start a preview but not act on drafts", () => {
    expect(roleMayCall("product_manager", "POST", "pulses/preview")).toBe(true);
    expect(roleMayCall("support_agent", "POST", "pulses/preview")).toBe(false);
    expect(roleMayCall("product_manager", "POST", "drafts/d1/approve")).toBe(false);
    expect(roleMayCall("support_agent", "POST", "drafts/d1/approve")).toBe(true);
  });
  it("lets everyone read", () => {
    for (const r of ["support_agent", "product_manager", "admin"] as const) {
      expect(roleMayCall(r, "GET", "queue")).toBe(true);
      expect(roleMayCall(r, "GET", "explainers")).toBe(true);
    }
  });
  it("lets only an admin create an email draft", () => {
    expect(roleMayCall("admin", "POST", "pulses/p1/email-draft")).toBe(true);
    expect(roleMayCall("product_manager", "POST", "pulses/p1/email-draft")).toBe(false);
    expect(roleMayCall("support_agent", "POST", "pulses/p1/email-draft")).toBe(false);
  });

  it("refuses a republish except for an admin, and any unknown path", () => {
    expect(roleMayCall("product_manager", "POST", "pulses/p1/republish")).toBe(false);
    expect(pathAllowed("admin/secrets")).toBe(false);
    expect(roleMayCall("admin", "GET", "../etc/passwd")).toBe(false);
  });
});
