import type { NextConfig } from "next";

/**
 * Dev: frontend on :3000 proxies /api/* to the local LOOP service on :8765.
 * Prod: the backend serves the static export from frontend/out on the same
 * origin, so requests are relative and no proxy is needed.
 */
const backend = process.env.LOOP_BACKEND_URL ?? "http://127.0.0.1:8765";
const isProd = process.env.NODE_ENV === "production";

const nextConfig: NextConfig = {
  ...(isProd ? { output: "export" as const } : {}),
  images: { unoptimized: true },
  ...(isProd
    ? {}
    : {
        async rewrites() {
          return [{ source: "/api/:path*", destination: `${backend}/api/:path*` }];
        },
      }),
};

export default nextConfig;
