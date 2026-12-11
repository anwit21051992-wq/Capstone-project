import { redirect } from "next/navigation";
import { Shell } from "@/components/Shell";
import { alerts, currentSession, queue } from "@/lib/api";

export const dynamic = "force-dynamic";

export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const session = await currentSession();
  if (!session) redirect("/login");
  const [q, a] = await Promise.all([queue(), alerts()]);
  return (
    <Shell session={session} queueCount={q.data?.count ?? null} alerts={a.data?.items ?? []}>
      {children}
    </Shell>
  );
}
