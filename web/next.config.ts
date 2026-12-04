import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

export default function nextConfig(phase: string): NextConfig {
  // A production build must not remove files used by the running dev server.
  return {
    distDir: phase === PHASE_DEVELOPMENT_SERVER ? ".next-dev" : ".next",
    experimental: { middlewareClientMaxBodySize: "25mb" },
    // Keep modules warm while operators spend time reviewing a task.
    ...(phase === PHASE_DEVELOPMENT_SERVER
      ? { onDemandEntries: { maxInactiveAge: 15 * 60 * 1000, pagesBufferLength: 16 } }
      : {}),
  };
}
