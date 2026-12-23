import fs from "node:fs";
import path from "node:path";

export const verdicts = {
  passed: "已确认停播", failed: "未按时停播", no_overlap: "未形成重叠", uncertain: "待确认", skipped: "未执行",
};

export type BargeAttempt = {
  outcome: keyof typeof verdicts;
  reason: string;
  turn: number;
  case_id: string;
  actual_delay_ms?: number;
  request_ms?: number;
  stop_ms?: number;
  flush_ms?: number;
  recognized?: boolean;
  asr_match?: boolean;
  replied?: boolean;
};

export function readBarge(value: unknown): BargeAttempt | undefined {
  if (!value || typeof value !== "object") return;
  const a = value as BargeAttempt;
  if (typeof a.reason !== "string" || !Object.hasOwn(verdicts, a.outcome)) return;
  return a;
}

export function readBargeSummary(dir: string) {
  try {
    const {barge} = JSON.parse(fs.readFileSync(path.join(dir, "batch", "summary.json"), "utf8"));
    if (!Array.isArray(barge?.attempts)) return;
    const rows: BargeAttempt[] = barge.attempts.map(readBarge);
    if (!rows.every(a => a && typeof a.case_id === "string" && Number.isSafeInteger(a.turn))) return;
    const count = (outcome: keyof typeof verdicts) => rows.filter(a => a.outcome === outcome).length;
    const passed = count("passed"), failed = count("failed");
    const stops = rows.flatMap(a => typeof a.stop_ms === "number" && a.outcome === "passed" ? [a.stop_ms] : []);
    return { rows, passed, failed, decided: passed + failed, missed: count("no_overlap"),
      uncertain: count("uncertain"), skipped: count("skipped"),
      mean: stops.length ? Math.round(stops.reduce((s, n) => s + n, 0) / stops.length) : undefined };
  } catch {
    return;
  }
}
