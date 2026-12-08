import path from "node:path";
import fs from "node:fs";
import { createHash } from "node:crypto";
import { jobsRoot } from "./paths";

export const voiceReports: Record<string,string> = {
  "turns.html":"quality/turns.html", "turns.csv":"quality/turns.csv", "ASR待复核.csv":"quality/ASR待复核.csv",
  "turn_results.csv":"turn_results.csv", "batch_results.csv":"batch_results.csv",
};
export function voiceAttempt(job: string, attempt: string) {
  return /^job_[0-9A-Za-z_-]+$/.test(job) && /^[1-9]\d{0,8}$/.test(attempt)
    ? path.join(jobsRoot(),job,"attempts",attempt) : null;
}
export function voiceCaseDir(dir: string, id: string) {
  return path.join(dir,"cases",createHash("sha256").update(id).digest("hex").slice(0,24));
}

export function readDisplayMetrics(dir: string): [string, string][] {
  try {
    const file = path.join(dir, "batch", "quality", "summary.json");
    const { display_metrics } = JSON.parse(fs.readFileSync(file, "utf8"));
    return Object.entries(display_metrics ?? {}).filter((row): row is [string, string] => typeof row[1] === "string");
  } catch {
    return [];
  }
}
