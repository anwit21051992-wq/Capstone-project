import Link from "next/link";
import { NavLinks } from "./NavLinks";
import type { ReactNode } from "react";
import { ArrowLeftRight } from "./icons";
import { AlertBanner } from "./AlertBanner";
import { SignOut } from "./SignOut";
import { DISCLAIMER } from "./ui";
import type { Session } from "@/lib/session";
import type { Alert } from "@/lib/types";

const ROLE_LABEL = { support_agent: "Support agent", product_manager: "Product manager", admin: "Admin" } as const;

export function Footer() {
  return (
    <footer className="border-t border-light-outline-variant bg-light-surface-container-lowest px-gutter-lg py-gutter-sm text-center font-label text-label-md text-light-on-surface-variant">
      {DISCLAIMER}
    </footer>
  );
}

export function Shell({
  session, queueCount, alerts, children,
}: { session: Session; queueCount?: number | null; alerts: Alert[]; children: ReactNode }) {
  const initials = session.name.split(/\s+/).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
  return (
    <div className="flex min-h-screen bg-light-background text-light-on-surface">
      <aside aria-label="Primary navigation" className="hidden w-60 shrink-0 flex-col justify-between border-r border-light-outline-variant bg-light-surface-container-lowest lg:flex">
        <div>
          <div className="flex h-16 items-center border-b border-light-outline-variant px-gutter-lg">
            <Link href="/" className="flex items-center gap-gutter-sm">
              <span className="flex h-7 w-7 items-center justify-center rounded bg-light-primary text-light-on-primary"><ArrowLeftRight size={16} aria-hidden /></span>
              <span className="font-headline text-title-md">Groww Loop</span>
            </Link>
          </div>
          <NavLinks queueCount={queueCount} />
        </div>
        <div className="flex flex-col gap-gutter-sm border-t border-light-outline-variant p-gutter-md">
          <div className="flex items-center gap-gutter-sm">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-light-secondary-container font-label text-label-md text-light-on-secondary-container" aria-hidden>{initials}</div>
            <div className="flex min-w-0 flex-col">
              <span className="truncate font-label text-label-lg">{session.name}</span>
              <span className="w-fit rounded-sm bg-light-secondary-container px-1.5 py-0.5 font-label text-label-sm text-light-on-secondary-container">{ROLE_LABEL[session.role]}</span>
            </div>
          </div>
          <SignOut />
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-16 items-center justify-between gap-gutter-md border-b border-light-outline-variant bg-light-surface-container-lowest px-gutter-lg">
          <h2 className="font-headline text-headline-md lg:hidden">Groww Loop</h2>
          <span className="hidden lg:block" />
          <div className="flex items-center gap-gutter-sm">
            <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-full bg-light-success" />
            <span className="hidden font-label text-label-md text-light-on-surface-variant sm:inline">Connected</span>
          </div>
        </header>
        <AlertBanner alerts={alerts} />
        <NavLinks queueCount={queueCount} compact />
        <main className="mx-auto flex w-full max-w-[1200px] flex-1 flex-col gap-gutter-md p-gutter-lg">{children}</main>
        <Footer />
      </div>
    </div>
  );
}
