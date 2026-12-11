"use client";
import { useState } from "react";
import { AlertTriangle, Info, XCircle } from "./icons";
import { send } from "@/lib/client";
import { cx } from "./ui";
import type { Alert } from "@/lib/types";

const STYLE: Record<string, string> = {
  info: "bg-light-info-container text-light-on-info-container",
  warning: "bg-light-warning-container text-light-on-warning-container",
  error: "bg-light-error-container text-light-on-error-container",
};

/** Unacknowledged alerts from the run log (task 5.15). Acknowledging one is a recorded action, not a dismiss. */
export function AlertBanner({ alerts }: { alerts: Alert[] }) {
  const [gone, setGone] = useState<string[]>([]);
  const [failed, setFailed] = useState<string | null>(null);
  const shown = alerts.filter((a) => !gone.includes(a.alert_id));
  if (shown.length === 0) return null;
  return (
    <div className="flex flex-col" role="region" aria-label="Alerts">
      {shown.map((a) => {
        const Icon = a.severity === "error" ? XCircle : a.severity === "warning" ? AlertTriangle : Info;
        return (
          <div key={a.alert_id} role={a.severity === "error" ? "alert" : "status"} className={cx("flex items-center gap-gutter-sm border-b border-light-outline-variant px-gutter-lg py-gutter-sm", STYLE[a.severity] ?? STYLE.info)}>
            <Icon size={16} aria-hidden />
            <span className="flex-1 font-label text-label-md">{a.message} <span className="font-mono text-mono-sm opacity-80">{a.code}</span></span>
            {failed === a.alert_id && <span className="font-label text-label-sm">Could not acknowledge. Try again.</span>}
            <button type="button" className="rounded border border-current px-gutter-sm py-0.5 font-label text-label-sm hover:bg-white/50"
              onClick={async () => { try { await send("POST", `alerts/${a.alert_id}/ack`); setGone((g) => [...g, a.alert_id]); } catch { setFailed(a.alert_id); } }}>
              Acknowledge
            </button>
          </div>
        );
      })}
    </div>
  );
}
