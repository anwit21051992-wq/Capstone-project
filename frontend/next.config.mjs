/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // The browser only ever talks to this app. `/api/*` is handled by app/api/[...path]/route.ts, which checks the
  // session and CSRF token and adds the service credential on the server (arch §10.3, §11.5).
};
export default nextConfig;
