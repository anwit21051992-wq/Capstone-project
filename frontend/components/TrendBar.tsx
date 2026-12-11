import { ArrowRight } from "./icons";
import { Chip, type Tone } from "./ui";
import type { ThemeTrend } from "@/lib/types";

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`);

/** This week against last week, as shares of all reviews. Only two points exist, so it is a pair of bars, not a line. */
export function TrendBar({ trend, status }: { trend: ThemeTrend | null; status: string | null }) {
  if (status === "baseline" || !trend) return <Chip tone="grey">Baseline: nothing to compare yet</Chip>;
  if (status === "not_comparable") return <Chip tone="amber">Taxonomy changed: not comparable</Chip>;
  const tone: Tone = trend.direction === "up" ? "amber" : trend.direction === "down" ? "green" : "grey";
  const words = { new: "New this week", up: "Up", down: "Down", flat: "Flat" } as const;
  const delta = trend.delta_points === null ? "" : ` ${trend.delta_points > 0 ? "+" : ""}${trend.delta_points.toFixed(1)} pts`;
  const w = (v: number | null) => `${Math.min(100, Math.max(2, (v ?? 0) * 100 * 4))}%`;
  return (
    <div className="flex flex-col gap-1" aria-label="Week on week">
      <div className="flex items-center gap-gutter-sm">
        <Chip tone={tone} icon={<ArrowRight size={12} aria-hidden />}>{trend.direction ? words[trend.direction] : "—"}{delta}</Chip>
        <span className="text-label-sm text-light-on-surface-variant tabular-nums">{pct(trend.previous_share)} then, {pct(trend.share)} now</span>
      </div>
      <div className="h-1.5 w-full max-w-xs rounded-full bg-light-surface-container-low" aria-hidden>
        <div className="mb-0.5 h-1.5 rounded-full bg-light-outline-variant" style={{ width: w(trend.previous_share) }} />
        <div className="h-1.5 rounded-full bg-light-primary" style={{ width: w(trend.share) }} />
      </div>
    </div>
  );
}
