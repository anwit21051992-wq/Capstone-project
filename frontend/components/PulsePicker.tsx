"use client";
import { useRouter } from "next/navigation";

export interface PulseOption { id: string; label: string }

/** Pick which week's pulse to read. The choice is the `pulse` query parameter, so a pulse can be linked to. */
export function PulsePicker({ options, selected }: { options: PulseOption[]; selected: string }) {
  const router = useRouter();
  return (
    <label className="flex items-center gap-gutter-sm font-label text-label-md text-light-on-surface-variant">
      Week
      <select value={selected} onChange={(e) => router.push(`/pulse?pulse=${encodeURIComponent(e.target.value)}`)}
        className="min-h-[40px] rounded border border-light-outline-variant bg-light-surface-container-lowest px-gutter-sm text-body-md text-light-on-surface">
        {options.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
      </select>
    </label>
  );
}
