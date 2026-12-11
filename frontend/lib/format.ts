const dateFmt = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });
const timeFmt = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });

const parse = (v: string | null | undefined): Date | null => {
  if (!v) return null;
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(v) ? v : `${v}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
};

export const fmtDate = (v: string | null | undefined) => (parse(v) ? dateFmt.format(parse(v)!) : "—");
export const fmtDay = (v: string | null | undefined) => (parse(v) ? dayFmt.format(parse(v)!) : "—");
export const fmtTime = (v: string | null | undefined) => (parse(v) ? `${timeFmt.format(parse(v)!)} IST` : "—");

export function ago(v: string | null | undefined, now: number = Date.now()): string {
  const d = parse(v);
  if (!d) return "—";
  const m = Math.max(0, Math.round((now - d.getTime()) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  if (m < 60 * 24) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} d ago`;
}

/** Days since a date, for the freshness chip on a source. */
export function ageDays(v: string | null | undefined, now: number = Date.now()): number | null {
  const d = parse(v);
  return d ? Math.floor((now - d.getTime()) / 86400000) : null;
}

export const label = (s: string | null | undefined) => (s ? s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()) : "—");
