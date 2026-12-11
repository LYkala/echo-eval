import path from "node:path";
import fs from "node:fs";
import { createHash } from "node:crypto";
import { jobsRoot } from "./paths";
import { scoringStatus, type VoiceScoringSignal } from "./voice-scoring";
import type { DashboardMetric, DashboardMetrics } from "./evaluation-dashboard-types";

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

export function readDialogueDashboardMetrics(dir: string): DashboardMetrics {
  try {
    const file = path.join(dir, "batch", "quality", "summary.json");
    const report = JSON.parse(fs.readFileSync(file, "utf8"));
    const metrics: DashboardMetrics = {};
    function add(key: DashboardMetric, value: unknown, count: unknown, unit: string, evidence?: unknown) {
      if (typeof value !== "number" || !Number.isFinite(value) || typeof count !== "number" || !Number.isSafeInteger(count) || count <= 0) return;
      const inferred = typeof evidence === "number" && Number.isSafeInteger(evidence) && evidence > 0 && evidence <= count
        ? ` · 推定 ${evidence}` : "";
      metrics[key] = { value, samples: `${count} ${unit}${inferred}` };
    }

    // The per-language numeric summaries mix character and word error rates.
    // The display metric applies the existing character-based report definition to all languages.
    const display = report?.display_metrics?.["ASR 字符准确率"];
    const asr = typeof display === "string" ? /^(-?\d+(?:\.\d+)?)%（(\d+) 轮）$/.exec(display) : null;
    if (asr) add("asrAccuracy", Number(asr[1]), Number(asr[2]), "轮", report.coverage?.asr?.inferred);
    add("replyQuality", report?.text_mean, report?.text_status?.scored, "轮", report?.coverage?.text?.inferred);
    add("firstAudio", report?.first_audio_ms_mean, report?.first_audio_ms_count, "轮", report?.coverage?.first_audio_ms?.inferred);
    add("asrFirst", report?.asr_first_ms_mean, report?.asr_first_ms_count, "轮", report?.coverage?.asr_first_ms?.inferred);
    add("ttsMos", report?.mos_mean, report?.mos_status?.scored, "轮", report?.coverage?.mos?.inferred);
    add("dialogueMos", report?.e2e_mos_mean, report?.e2e_mos_status?.scored, "场");
    return metrics;
  } catch {
    return {};
  }
}
