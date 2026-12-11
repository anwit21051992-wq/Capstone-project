import { proxyRequest } from "@/lib/proxy";

export const dynamic = "force-dynamic";

function env() {
  return {
    backendUrl: process.env.BACKEND_URL ?? "http://127.0.0.1:8000",
    apiToken: process.env.API_TOKEN ?? "",
    sessionSecret: process.env.SESSION_SECRET ?? "",
  };
}

async function handle(req: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  return proxyRequest(req, path.join("/"), env());
}

export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE };
