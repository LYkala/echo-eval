import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

export default function nextConfig(phase: string): NextConfig {
  // A production build must not remove files used by the running dev server.
  if (phase !== PHASE_DEVELOPMENT_SERVER) return { distDir: ".next" };

  return {
    distDir: ".next-dev",
    // Keep modules warm while operators spend time reviewing a task.
    onDemandEntries: { maxInactiveAge: 15 * 60 * 1000, pagesBufferLength: 16 },
  };
}
