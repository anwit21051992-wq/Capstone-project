// Which role may call which backend route (arch §10.3). The backend still has one operator token, so this is
// enforced here until it has roles of its own (task 3.17).
import type { Role } from "./session";

const RANK: Record<Role, number> = { support_agent: 1, product_manager: 2, admin: 3 };

interface Rule {
  method: string;
  pattern: RegExp;
  minRole?: Role;
  only?: Role[];
}

const RULES: Rule[] = [
  { method: "POST", pattern: /^explainers\/[^/]+\/retire$/, only: ["admin"] },
  { method: "POST", pattern: /^pulses\/preview$/, only: ["product_manager", "admin"] },
  { method: "POST", pattern: /^pulses\/[^/]+\/republish$/, only: ["admin"] },
  { method: "POST", pattern: /^pulses\/[^/]+\/email-draft$/, only: ["admin"] },
  { method: "POST", pattern: /^(questions|drafts\/[^/]+\/(approve|edit|reject|refine))$/, only: ["support_agent", "admin"] },
];

const ALLOWED_PREFIXES = ["questions", "queue", "drafts", "pulses", "runs", "sources", "alerts", "explainers", "reviews"];

export function pathAllowed(path: string): boolean {
  return ALLOWED_PREFIXES.includes(path.split("/")[0]);
}

export function roleMayCall(role: Role, method: string, path: string): boolean {
  if (!pathAllowed(path)) return false;
  const rule = RULES.find((r) => r.method === method.toUpperCase() && r.pattern.test(path));
  if (!rule) return true;
  if (rule.only) return rule.only.includes(role);
  return RANK[role] >= RANK[rule.minRole ?? "support_agent"];
}

export const can = {
  retireExplainer: (r: Role) => r === "admin",
  createEmailDraft: (r: Role) => r === "admin",
  runPreview: (r: Role) => r === "product_manager" || r === "admin",
  actOnDrafts: (r: Role) => r === "support_agent" || r === "admin",
};
