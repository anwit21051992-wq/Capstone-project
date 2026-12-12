import { LoginForm } from "./LoginForm";
import { Footer } from "@/components/Shell";
import { ArrowLeftRight } from "@/components/icons";
import { DEMO_LOGIN, demoMode } from "@/lib/users";

export const dynamic = "force-dynamic";

export default function LoginPage() {
  return (
    <div className="flex min-h-screen flex-col bg-light-background">
      <main className="flex flex-1 items-center justify-center p-gutter-lg">
        <div className="w-full max-w-sm rounded-md border border-light-outline-variant bg-light-surface-container-lowest p-gutter-xl">
          <div className="mb-gutter-lg flex items-center gap-gutter-sm">
            <span className="flex h-8 w-8 items-center justify-center rounded bg-light-primary text-light-on-primary"><ArrowLeftRight size={18} aria-hidden /></span>
            <h1 className="font-headline text-headline-md">Groww Loop</h1>
          </div>
          <p className="mb-gutter-lg text-body-md text-light-on-surface-variant">Sign in to review drafts and the weekly pulse.</p>
          {demoMode() && (
            <p className="mb-gutter-md rounded border border-light-outline-variant bg-light-surface-container-low p-gutter-sm text-body-md" data-testid="demo-credentials">
              Demo sign-in: user <span className="font-mono">{DEMO_LOGIN.id}</span>, password <span className="font-mono">{DEMO_LOGIN.password}</span>
            </p>
          )}
          <LoginForm />
        </div>
      </main>
      <Footer />
    </div>
  );
}
