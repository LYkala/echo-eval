import fs from "node:fs";
import path from "node:path";
import { voiceReportRows } from "./voice-report-csv";

// Read one sealed attempt. Recovery probes and retries do not represent extra questions.
export function readDialogueDiagnostics(dir: string) {
  try {
    const batch = path.join(dir, "batch");
    const quality = path.join(batch, "quality");
    const report = JSON.parse(fs.readFileSync(path.join(quality, "summary.json"), "utf8"));
    if (report.state !== "completed" || !report.asr_tail || !report.processed_rounds) return;
    const events = JSON.parse(fs.readFileSync(path.join(batch, "summary.json"), "utf8")).recovery_events;
    if (!Array.isArray(events)) return;
    const resumes = new Map<string, string>();
    const alerts = new Set<string>();
    const resumedCases = new Set<string>();
    const id = (c: string, n: number) => JSON.stringify([c, n]);
    for (const e of events) {
      if (e?.kind !== "resume_turn" && e?.kind !== "caption_warning") continue;
      if (typeof e.case_id !== "string" || !e.case_id || !Number.isSafeInteger(e.turn) || e.turn < 1) return;
      const key = id(e.case_id, e.turn);
      if (e.kind === "caption_warning") alerts.add(key);
      else if (!resumes.has(key)) resumes.set(key, e.reason);
    }
    const seen = new Set<string>();
    let resumed = 0, errors = 0, idle = 0, early = 0, truncated = 0, alsoResumed = 0;
    const warnings: string[] = [];
    const starts: string[] = [];
    for (const { headers, row } of voiceReportRows(path.join(quality, "turns.csv"))) {
      const n = Number(row[1]);
      const key = id(row[0], n);
      if (seen.has(key) || headers.length !== row.length || !row[0] || !Number.isSafeInteger(n) || n < 1) return;
      seen.add(key);
      const field = (name: string) => row[headers.indexOf(name)];
      if (!field("正文已播放") || field("交互说明") === undefined) return;
      if (field("正文已播放") !== "是") continue;
      if (alerts.has(key)) warnings.push(row[0] + "/" + n);
      const reset = field("交互说明") === "原会话已中断，新会话补播";
      if (reset) {
        resumed++;
        if (resumes.has(key)) {
          resumedCases.add(row[0]);
          starts.push(row[0] + "/" + n);
          if (resumes.get(key) === "ERROR") errors++;
          if (resumes.get(key) === "IDLE_TIMEOUT") idle++;
        }
      }
      if (field("ASR 尾字判定") === "提前终稿") {
        if (!["是", "否"].includes(field("疑似截断"))) return;
        early++;
        if (field("疑似截断") === "是") truncated++;
        if (reset) alsoResumed++;
      }
    }
    if (seen.size !== report.processed_rounds || early !== report.asr_tail.early
        || resumed !== (report.interaction?.reasons?.["原会话已中断，新会话补播"] ?? 0)
        || (!early && !resumed && !warnings.length)) return;
    return { starts, cases: resumedCases.size, errors, idle, resumed, early, truncated, alsoResumed, warnings };
  } catch {
    // Older clients and partial uploads may lack either source.
    return;
  }
}
