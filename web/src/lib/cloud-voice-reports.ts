import path from "node:path";
import fs from "node:fs";
import { createHash } from "node:crypto";
import { jobsRoot } from "./paths";
import { scoringStatus, type VoiceScoringSignal } from "./voice-scoring";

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

const coverageLabels = {
  asr: "ASR 字符准确率", asr_first_ms: "ASR 首字时延", first_audio_ms: "端到端首音时延",
  text: "文本回复质量", mos: "TTS 播报 MOS", e2e_mos: "端到端 MOS",
};

export function readVoiceScoring(dir: string, signal?: VoiceScoringSignal) {
  const read = (name: string) => {
    try {
      return JSON.parse(fs.readFileSync(path.join(dir, "batch", name), "utf8"));
    } catch {
      return undefined;
    }
  };
  return scoringStatus(signal, read("quality/summary.json"),
    signal?.played == null ? read("summary.json")?.played_rounds : undefined);
}

export function readCoverage(dir: string) {
  try {
    const { coverage } = JSON.parse(fs.readFileSync(path.join(dir, "batch", "quality", "summary.json"), "utf8"));
    return Object.entries(coverageLabels).flatMap(([key, label]) => {
      const row = coverage?.[key];
      if (!row || ![row.total, row.scored, row.inferred].every(Number.isSafeInteger) || row.total <= 0) return [];
      return [{ label, total: row.total, scored: row.scored, inferred: row.inferred,
        unit: key === "e2e_mos" ? "场" : "轮", percent: (row.scored * 100 / row.total).toFixed(1) }];
    });
  } catch {
    return [];
  }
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
