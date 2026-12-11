"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, BookOpen, Home, Inbox, ShieldCheck } from "./icons";
import { cx } from "./ui";

const NAV = [
  { href: "/", label: "Home", icon: Home },
  { href: "/queue", label: "Queue", icon: Inbox },
  { href: "/pulse", label: "Weekly Pulse", icon: Activity },
  { href: "/explainers", label: "Explainers", icon: BookOpen },
  { href: "/sources", label: "Sources", icon: ShieldCheck },
] as const;

export function NavLinks({ queueCount, compact = false }: { queueCount?: number | null; compact?: boolean }) {
  const path = usePathname();
  const isOn = (href: string) => (href === "/" ? path === "/" : path === href || path.startsWith(`${href}/`));
  if (compact) {
    return (
      <nav aria-label="Primary navigation (small screens)" className="flex gap-gutter-sm overflow-x-auto border-b border-light-outline-variant bg-light-surface-container-lowest px-gutter-md py-gutter-sm lg:hidden">
        {NAV.map(({ href, label }) => (
          <Link key={href} href={href} aria-current={isOn(href) ? "page" : undefined}
            className={cx("whitespace-nowrap rounded px-gutter-sm py-1 font-label text-label-md", isOn(href) ? "bg-light-primary-container text-light-on-primary-container" : "text-light-on-surface-variant")}>{label}</Link>
        ))}
      </nav>
    );
  }
  return (
    <nav className="flex flex-col gap-gutter-xs p-gutter-md">
      {NAV.map(({ href, label, icon: Icon }) => (
        <Link key={href} href={href} aria-current={isOn(href) ? "page" : undefined}
          className={cx("flex min-h-[40px] items-center justify-between rounded px-gutter-sm py-gutter-sm", isOn(href) ? "bg-light-primary-container text-light-on-primary-container" : "text-light-on-surface-variant hover:bg-light-surface-container-low hover:text-light-on-surface")}>
          <span className="flex items-center gap-gutter-sm"><Icon size={18} aria-hidden /><span className="font-label text-label-lg">{label}</span></span>
          {href === "/queue" && typeof queueCount === "number" && queueCount > 0 && (
            <span role="status" aria-label={`${queueCount} waiting`} className="rounded-full bg-light-primary-container px-gutter-sm py-0.5 font-label text-label-sm tabular-nums text-light-on-primary-container">{queueCount}</span>
          )}
        </Link>
      ))}
    </nav>
  );
}
