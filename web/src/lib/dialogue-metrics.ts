import fs from "node:fs";
import path from "node:path";
import { latencyStatistics } from "./latency-statistics";
import { voiceReportRows } from "./voice-report-csv";
import type { BargeAttempt } from "./dialogue-barge";

type Stats = { count: number; mean: number | null; p50: number | null; p90: number | null };
export const segmentColumns = {
  tail_to_final_ms: "尾音至末次终稿(ms)",
  final_to_output_ms: "末次终稿至首播(ms)",
  output_to_audio_ms: "首播至首音(ms)",
  tail_to_output_ms: "尾音至首播(ms)",
  tail_to_audio_ms: "端到端首音时延（ms）",
} as const;
export type Segment = keyof typeof segmentColumns;
type Verdicts = {
  total: number; completed: number; incomplete: number; pending: number; notRun: number;
  ordinary: number; interruptions: number; success: number; failed: number; unconfirmed: number;
  reasons: Record<string, number>;
};
export type DialogueMetrics = {
  verdicts?: Verdicts;
  asrTail?: Stats & { early: number; boundary: number; missing: number };
  perMetric: boolean;
  planned: number;
  plannedInterruptions?: number;
  played: number;
  success: number;
  pending: number;
  notRun: number;
  threshold: number;
  reasons: Record<string, number>;
  empty: number;
  matches: number;
  truncated: number;
  asr: Stats;
  successAsr: Stats;
  asrFirst: Stats;
  audio: Stats;
  text: Stats;
  mos: Stats;
  session: Stats;
  segments: Record<Segment, Stats>;
  merged: boolean;
};

const number = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? x : null);
const count = (x: unknown) => (typeof x === "number" && Number.isSafeInteger(x) && x >= 0 ? x : 0);
function stat(n: unknown, value: unknown, p50?: unknown, p90?: unknown): Stats {
  return { count: count(n), mean: count(n) ? number(value) : null, p50: number(p50), p90: number(p90) };
}
function segments(calc: (k: Segment) => Stats) {
  return Object.fromEntries((Object.keys(segmentColumns) as Segment[]).map((k) => [k, calc(k)])) as DialogueMetrics["segments"];
}

export function bargeBreakdown(rows: BargeAttempt[]) {
  const overlap = rows.filter(a => a.overlap === true);
  const passed = overlap.filter(a => a.outcome === "passed");
  const pairs = overlap.filter(a => a.stop_pair_verified === true);
  function times(key: "request_ms" | "stop_ms" | "flush_ms" | "acoustic_stop_ms" | "onset_delay_ms",
                 samples = key === "onset_delay_ms" ? overlap : passed) {
    return latencyStatistics(samples.flatMap(a => {
      const n = number(a[key]);
      return n !== null && n >= 0 ? [n] : [];
    }));
  }
  return {
    overlap: overlap.length, recognized: overlap.filter(a => a.recognized === true).length,
    replied: overlap.filter(a => a.replied === true).length,
    request: times("request_ms"), stop: times("stop_ms"), flush: times("flush_ms"),
    acoustic: times("acoustic_stop_ms"), onset: times("onset_delay_ms"),
    paired: { request: times("request_ms", pairs), stop: times("stop_ms", pairs), flush: times("flush_ms", pairs) },
  };
}

function tailSummary(s: ReturnType<typeof JSON.parse>, played: number): DialogueMetrics["asrTail"] {
  if (!s || ![s.count, s.early, s.boundary, s.missing].every(n => n === count(n))
      || s.count + s.early + s.boundary + s.missing !== played
      || (s.count && ![s.mean, s.p50, s.p90].every(v => number(v) !== null && v >= 0))) return;
  return { ...stat(s.count, s.mean, s.p50, s.p90), early: s.early, boundary: s.boundary, missing: s.missing };
}
function verdicts(total: number, execution: Record<string, unknown>, interaction: Record<string, unknown>,
                  running: boolean): Verdicts | undefined {
  if (!execution || !interaction) return;
  const keys = [execution.completed, execution.incomplete, execution.pending, execution.not_run,
    interaction.success, interaction.failed, interaction.pending, interaction.planned_interruptions];
  if (!keys.every(n => n === count(n))) return;
  const [completed, incomplete, pending, notRun, success, failed, unconfirmed, interruptions] = keys.map(count);
  const observed = completed + incomplete + pending + notRun;
  const ordinary = completed - interruptions;
  if (observed > total || (!running && observed !== total) || success + failed + unconfirmed !== ordinary) return;
  const reasons = Object.fromEntries(Object.entries(interaction.reasons ?? {}).filter((r): r is [string, number] => count(r[1]) > 0));
  return { total, completed, incomplete, pending, notRun, ordinary, interruptions, success, failed, unconfirmed, reasons };
}

export function parseDialogueMetrics(report: ReturnType<typeof JSON.parse>): DialogueMetrics | undefined {
  const q = report?.qa;
  if (!count(q?.planned) || q.success !== count(q.success) || q.success > q.planned) return;
  return {
    verdicts: verdicts(q.planned + count(q.planned_interruptions), report.execution, report.interaction, report.state === "running"),
    asrTail: tailSummary(report.asr_tail, count(q.played)),
    perMetric: report.metric_scope === "per_metric",
    planned: q.planned,
    plannedInterruptions: count(q.planned_interruptions),
    success: q.success,
    played: count(q.played),
    pending: count(q.pending),
    notRun: count(q.not_run),
    threshold: number(q.threshold) ?? 80,
    merged: false,
    empty: count(q.empty_asr),
    matches: count(q.sentence_matches),
    truncated: count(q.suspected_truncations),
    reasons: Object.fromEntries(Object.entries(q.reasons ?? {}).filter((r): r is [string, number] => count(r[1]) > 0)),
    asr: stat(q.asr_count, q.asr_accuracy),
    successAsr: stat(q.asr_success_count, q.asr_success_accuracy),
    text: stat(report.text_status?.scored, report.text_mean),
    mos: stat(report.mos_status?.scored, report.mos_mean),
    session: stat(report.e2e_mos_status?.scored, report.e2e_mos_mean),
    asrFirst: stat(report.asr_first_ms_count, report.asr_first_ms_mean, report.asr_first_ms_p50, report.asr_first_ms_p90),
    audio: stat(report.first_audio_ms_count, report.first_audio_ms_mean, report.first_audio_ms_p50, report.first_audio_ms_p90),
    segments: segments((k) => {
      const s = report.latency_segments?.[k];
      return stat(s?.count, s?.mean, s?.p50, s?.p90);
    }),
  };
}

type Turn = Record<string, string>;
function mergedTail(played: Turn[]): DialogueMetrics["asrTail"] {
  if (!played.length) return;
  const values: number[] = [];
  let early = 0, boundary = 0, missing = 0;
  for (const row of played) {
    const status = row["ASR 尾字判定"];
    if (status === "缺证据") { missing++; continue; }
    const raw = row["ASR 尾字时延原值(ms)"]?.trim();
    if (!raw || !Number.isFinite(Number(raw))) return;
    const value = Number(raw);
    if (status === "有效" && value >= 0) values.push(value);
    else if (status === "提前终稿" && value < 0) early++;
    else if (status === "时钟边界") boundary++;
    else return;
  }
  return { ...latencyStatistics(values), early, boundary, missing };
}
function mergedVerdicts(rows: Turn[], total: number, missing: number, running: boolean) {
  const e = { completed: 0, incomplete: 0, pending: 0, not_run: missing };
  const i = { success: 0, failed: 0, pending: 0, planned_interruptions: 0 };
  const reasons = new Map<string, number>();
  for (const row of rows) {
    const device = row["设备交互"];
    switch (row["测试执行"]) {
      case "已完成": e.completed++; break;
      case "未完成": e.incomplete++; break;
      case "待确认": e.pending++; break;
      case "未执行": e.not_run++; break;
      default: return; // An older row cannot be classified from QA or playback alone.
    }
    if (row["测试执行"] !== "已完成") {
      if (device !== "未评估") return;
      continue;
    }
    switch (device) {
      case "成功": i.success++; break;
      case "失败": i.failed++; break;
      case "待确认": i.pending++; break;
      case "计划打断": i.planned_interruptions++; break;
      default: return;
    }
    const reason = row["交互说明"];
    if (reason && (device === "失败" || device === "待确认")) reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
  }
  return verdicts(total, e, { ...i, reasons: Object.fromEntries(reasons) }, running);
}

function values(rows: Turn[], key: string, nonnegative = false) {
  return latencyStatistics(rows.flatMap((r) => {
    if (!r[key]?.trim()) return [];
    const value = Number(r[key]);
    return nonnegative && value < 0 ? [] : [value];
  }));
}
function characters(rows: Turn[]) {
  let refs = 0,
    errors = 0,
    samples = 0;
  for (const row of rows) {
    if (!row["参考字符数"] || !row["字符错误数"]) continue;
    const n = Number(row["参考字符数"]),
      e = Number(row["字符错误数"]);
    if (count(n) > 0 && count(e) === e) {
      samples++;
      refs += n;
      errors += e;
    }
  }
  return stat(samples, refs ? 1 - errors / refs : null);
}

// A rerun may cover just one case. Replace individual (case, turn) rows;
// never average averages or count the repeated plan a second time.
function merge(first: DialogueMetrics, dirs: string[]): DialogueMetrics | undefined {
  const distinct = new Map<string, Turn>();
  const independent = new Set<Turn>();
  let running = false;
  for (const dir of dirs) {
    const file = path.join(dir, "turns.csv");
    if (!fs.existsSync(file)) return;
    const batch = JSON.parse(fs.readFileSync(path.join(dir, "summary.json"), "utf8"));
    if (parseDialogueMetrics(batch)?.threshold !== first.threshold) return;
    running = batch.state === "running";
    let records = 0;
    for (const { headers, row } of voiceReportRows(file)) {
      const fields: Turn = Object.fromEntries(headers.map((key, i) => [key, row[i] ?? ""]));
      if (!["成功", "失败", "待确认", "未执行", "计划打断"].includes(fields["问答结果"]) || row.length !== headers.length) return;
      records++;
      if (batch.metric_scope === "per_metric") independent.add(fields);
      distinct.set(JSON.stringify([row[0], Number(row[1])]), fields);
    }
    if (records !== batch.processed_rounds) return;
  }
  const rows = [...distinct.values()];
  const total = first.planned + (first.plannedInterruptions ?? 0);
  const plannedInterruptions = rows.filter(r => r["问答结果"] === "计划打断").length;
  if (rows.length > total || plannedInterruptions >= total) return;
  const passed = rows.filter((r) => r["问答结果"] === "成功");
  const played = rows.filter((r) => r["正文已播放"] === "是");
  // Older agents only certified successful rows. Keep each latest row's own rules.
  const eligible = played.filter((r) => independent.has(r) || r["问答结果"] === "成功");
  const reasons = new Map<string, number>();
  for (const row of rows) {
    const reason = row["问答原因"];
    if (reason && row["问答结果"] !== "成功" && row["问答结果"] !== "计划打断") reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
  }
  const missing = running ? 0 : total - rows.length;
  if (missing) reasons.set("未播放", (reasons.get("未播放") ?? 0) + missing);
  return {
    verdicts: mergedVerdicts(rows, total, missing, running),
    asrTail: mergedTail(played),
    perMetric: rows.some((r) => independent.has(r)),
    planned: total - plannedInterruptions, plannedInterruptions,
    threshold: first.threshold,
    merged: true,
    success: passed.length,
    played: played.length,
    notRun: reasons.get("未播放") ?? 0,
    pending: rows.filter((r) => r["问答结果"] === "待确认").length,
    reasons: Object.fromEntries(reasons),
    empty: reasons.get("空识别") ?? 0,
    matches: rows.filter((r) => r["字符错误数"] === "0" && Number(r["参考字符数"]) > 0).length,
    truncated: rows.filter((r) => r["疑似截断"] === "是").length,
    asr: characters(rows),
    successAsr: characters(passed),
    asrFirst: values(
      eligible.filter((r) => r["ASR文本事件"] !== "ASR_FINAL"),
      "ASR 首字时延（ms）", true,
    ),
    audio: values(eligible, segmentColumns.tail_to_audio_ms, true),
    text: values(eligible, "文本回复质量（百分制）"),
    mos: values(eligible, "TTS 播报 MOS（5 分制）"),
    session: values(rows, "端到端 MOS（每场一次，5 分制）"),
    segments: segments((k) => values(k === "tail_to_output_ms" || k === "tail_to_audio_ms" ? eligible : played,
      segmentColumns[k], k === "tail_to_audio_ms")),
  };
}

const cache = new Map<string, { stamp: string; result: DialogueMetrics | undefined }>();
function version(file: string) {
  const s = fs.statSync(file, { throwIfNoEntry: false });
  return s ? [s.ino, s.size, s.mtimeMs] : null;
}

// A queued language can be cancelled before an Agent ever claims it. There is
// then no attempt directory. Only a proven full replacement can stand alone.
function fullReplacement(attemptDir: string, n: number) {
  const job = JSON.parse(fs.readFileSync(path.join(attemptDir, "..", "..", "job.json"), "utf8"));
  const selected: unknown = job.remote?.caseIds;
  const p = job.progress;
  if (job.taskType !== "dialogue-voice" || job.remote?.attempt !== n || !Array.isArray(selected) ||
      !selected.length || selected.length !== p?.total || p.done !== p.total ||
      !job.voiceScoringByAttempt?.[n] || Object.keys(job.voiceScoringByAttempt).some(k => k !== String(n))) return false;
  const ids = new Set(selected);
  if (ids.size !== selected.length || selected.some(id => typeof id !== "string" || !id)) return false;
  for (const group of [job.results, p.cases]) {
    if (!Array.isArray(group) || group.length !== ids.size || group.some(r => !ids.has(r?.case_id)) ||
        new Set(group.map(r => r.case_id)).size !== ids.size) return false;
  }
  const dir = path.join(attemptDir, "batch", "quality");
  const report = JSON.parse(fs.readFileSync(path.join(dir, "summary.json"), "utf8"));
  if (report.state !== "completed" || report.processed_rounds !== report.qa?.planned + count(report.qa?.planned_interruptions)) return false;
  const turns = new Set<string>(), seen = new Set<string>();
  for (const {headers, row} of voiceReportRows(path.join(dir, "turns.csv"))) {
    const key = JSON.stringify([row[0], Number(row[1])]);
    if (row.length !== headers.length || !ids.has(row[0]) || turns.has(key)) return false;
    turns.add(key);
    seen.add(row[0]);
  }
  return seen.size === ids.size && turns.size === report.processed_rounds;
}

export function readDialogueMetrics(attemptDir: string): DialogueMetrics | undefined {
  try {
    const n = Number(path.basename(attemptDir));
    const retries = Number.isSafeInteger(n) && n > 1 && path.basename(path.dirname(attemptDir)) === "attempts";
    const dirs: string[] = [],
      stamps = [];
    for (let i = 1; i <= (retries ? n : 1); i++) {
      const attempt = retries ? path.join(path.dirname(attemptDir), String(i)) : attemptDir;
      const dir = path.join(attempt, "batch", "quality");
      const summary = version(path.join(dir, "summary.json"));
      if (!summary) {
        if (retries && i < n && !dirs.length && !fs.existsSync(attempt)) continue;
        return;
      }
      dirs.push(dir);
      stamps.push([summary, retries && version(path.join(dir, "turns.csv"))]);
    }
    if (retries && dirs.length !== n && (dirs.length !== 1 || !fullReplacement(attemptDir, n))) return;
    const stamp = JSON.stringify(stamps);
    const saved = cache.get(attemptDir);
    if (saved?.stamp === stamp) return saved.result;
    const first = parseDialogueMetrics(JSON.parse(fs.readFileSync(path.join(dirs[0], "summary.json"), "utf8")));
    const result = first && (dirs.length === 1 ? first : merge(first, dirs));
    if (cache.size >= 256) cache.delete(cache.keys().next().value!);
    cache.set(attemptDir, { stamp, result });
    return result;
  } catch {
    // Missing or partially uploaded reports must not manufacture an overall success rate.
    return;
  }
}
