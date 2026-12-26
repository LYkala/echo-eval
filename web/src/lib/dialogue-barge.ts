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
  onset_delay_ms?: number;
  onset_candidate_ms?: number;
  clock_error_ms?: number;
  overlap?: boolean;
  acoustic_stop_ms?: number;
  acoustic_note?: string;
  request_ms?: number;
  stop_ms?: number;
  stop_pair_verified?: boolean;
  flush_ms?: number;
  recognized?: boolean;
  asr_match?: boolean;
  replied?: boolean;
};

export function readBarge(value: unknown): BargeAttempt | undefined {
  if (!value || typeof value !== "object") return;
  const a = value as BargeAttempt;
  if (typeof a.reason !== "string" || !Object.hasOwn(verdicts, a.outcome)) return;
  if (a.acoustic_note != null && typeof a.acoustic_note !== "string") return;
  if (a.overlap != null && typeof a.overlap !== "boolean") return;
  if (a.stop_pair_verified != null && typeof a.stop_pair_verified !== "boolean") return;
  if (a.stop_pair_verified && (!a.overlap ||
      ![a.request_ms, a.stop_ms, a.flush_ms].every(n => typeof n === "number" && Number.isFinite(n) && n >= 0)
      || a.stop_ms !== a.request_ms! + a.flush_ms!)) return;
  return a;
}

export function readBargeSummary(dir: string) {
  try {
    const {barge} = JSON.parse(fs.readFileSync(path.join(dir, "batch", "summary.json"), "utf8"));
    if (!Array.isArray(barge?.attempts)) return;
    const rows: BargeAttempt[] = barge.attempts.map(readBarge);
    if (!rows.every(a => a && typeof a.case_id === "string" && a.case_id && Number.isSafeInteger(a.turn) && a.turn >= 2)) return;
    if (new Set(rows.map(a => JSON.stringify([a.case_id, a.turn]))).size !== rows.length
        || (barge.planned != null && barge.planned !== rows.length)) return;
    const count = (outcome: keyof typeof verdicts) => rows.filter(a => a.outcome === outcome).length;
    const passed = count("passed"), failed = count("failed");
    const stops = rows.flatMap(a => typeof a.stop_ms === "number" && Number.isFinite(a.stop_ms)
      && a.stop_ms >= 0 && a.outcome === "passed" ? [a.stop_ms] : []);
    return { rows, passed, failed, decided: passed + failed, missed: count("no_overlap"),
      uncertain: count("uncertain"), skipped: count("skipped"),
      mean: stops.length ? Math.round(stops.reduce((s, n) => s + n, 0) / stops.length) : undefined };
  } catch {
    return;
  }
}
