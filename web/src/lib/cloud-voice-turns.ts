import fs from "node:fs";
import path from "node:path";
import { readBarge } from "./dialogue-barge";
import { voiceCaseDir } from "./cloud-voice-reports";
import { readOriginal } from "./dialogue-original";
import { keyLog, type LogMeta } from "./dialogue-key-log";
import { voiceReportRows } from "./voice-report-csv";
import { latencyStatistics } from "./latency-statistics";

export const turnMetricNames = ["ASR 字符准确率", "ASR 首字时延（ms）", "端到端首音时延（ms）",
  "文本回复质量（百分制）", "TTS 播报 MOS（5 分制）"];
const sessionMetric = "端到端 MOS（每场一次，5 分制）";

// Collected separately from the quality report. Do not use a window estimate
// as a scored first audio sample, even if the ASR transcript was lost.
function observation(row?: Record<string, string>) {
  if (row?.["正文已播放"] !== "True" || !row["ASR日志状态"]) return;
  const raw = row["明确关联输出相对预计尾字(ms)"]?.trim();
  const linked = row["窗口用户发言数"] === "1" && row["关联首播的发言数"] === "1";
  const delay = linked && raw && Number.isSafeInteger(Number(raw)) ? Number(raw) : undefined;
  return {state: row["ASR日志状态"], delay};
}

export function readCaptureSummary(dir: string) {
  const rows = new Map<string, NonNullable<ReturnType<typeof observation>>>();
  for (const {headers, row} of voiceReportRows(path.join(dir, "batch", "turn_results.csv"))) {
    if (headers.length !== row.length) continue;
    const value = observation(Object.fromEntries(headers.map((h, i) => [h, row[i]])));
    if (value) rows.set(JSON.stringify([row[0], Number(row[1])]), value);
  }
  const all = [...rows.values()];
  if (!all.length) return;
  return {
    observed: all.length,
    compact: all.filter(r => r.state === "仅有ASR摘要，缺少原文").length,
    missing: all.filter(r => r.state === "未见有效终稿").length,
    delay: latencyStatistics(all.flatMap(r => r.delay === undefined ? [] : [r.delay])),
  };
}

function caseRows(file: string, caseId: string) {
  const result = new Map<number, Record<string, string>>();
  for (const {headers, row} of voiceReportRows(file)) {
    if (row[0] === caseId) result.set(Number(row[1]), Object.fromEntries(headers.map((key, col) => [key, row[col] ?? ""])));
  }
  return result;
}

type Capture = LogMeta & {
  turn?: number; expected_text?: string; asr_text?: string; reply_text?: string;
  question_device_start_ms?: number; speech_offset_ms?: string | number;
  window_diagnostics?: {asr_log?: string; timing_log_setup?: string};
  barge?: unknown;
  noise_mix?: {assetName?: string; measuredSnrDb?: number; gainDb?: number; region?: string};
  rounds?: Capture[]; question_event_index?: number; question_playback_completed?: boolean;
  note?: string; match_status?: string;
};
type VideoTrack = { file: string; offset_ms: number; duration_ms: number };

function videoOffset(tracks: VideoTrack[] | undefined, folder: string | undefined, meta?: Capture) {
  if (!Array.isArray(tracks) || folder === undefined || !meta?.question_playback_completed) return;
  const track = tracks.find(t => t?.file === (folder ? folder + "/" : "") + "steps/microphone.wav");
  if (!track || !Number.isFinite(track.offset_ms) || !(track.duration_ms > 0)) return;
  const bounds = meta.mic_start_device_bounds_ms;
  const tail = Number(meta.question_device_start_ms) + Number(meta.speech_offset_ms);
  const elapsed = Array.isArray(bounds) && bounds.length === 2 && bounds.every(Number.isFinite)
    ? tail - (bounds[0] + bounds[1]) / 2 : NaN;
  const offset = elapsed > 0 && elapsed < track.duration_ms ? Math.max(0, elapsed - 1000) : 0;
  return Math.max(0, Math.floor((track.offset_ms + offset) / 1000));
}
type Caption = {
  event?: string; text?: string; turn?: string; session_id?: string; text_id?: number | string;
  run?: string; request_id?: string; generation?: number; utterance?: number;
  revision?: string; part?: number; parts?: number; complete?: boolean; suppressed?: boolean;
};

function readJson<T>(file: string): T | undefined {
  try { return JSON.parse(fs.readFileSync(file, "utf8")); } catch { return undefined; }
}

function finalWindowCaption(events: Caption[], start: number) {
  const finals = events.slice(Math.max(0, start)).filter(e => e.event === "TTS_TEXT" && e.complete === true && !e.suppressed);
  const last = finals.at(-1);
  if (!last) return "";
  const count = last.parts ?? 1;
  if (!Number.isInteger(count) || count < 1 || count > finals.length) return "";
  if (count === 1) return (last.part ?? 1) === 1 ? last.text?.trim() || "" : "";

  const parts = new Map<number, string>();
  for (const event of finals) {
    if (event.run !== last.run || event.request_id !== last.request_id || event.generation !== last.generation ||
        event.session_id !== last.session_id || event.utterance !== last.utterance || event.turn !== last.turn ||
        event.text_id !== last.text_id || event.revision !== last.revision) continue;
    const index = event.part;
    if (event.parts !== count || index === undefined || !Number.isInteger(index) || index < 1 || index > count ||
        typeof event.text !== "string" || (parts.has(index) && parts.get(index) !== event.text)) return "";
    parts.set(index, event.text);
  }
  if (parts.size !== count) return "";
  return Array.from({length: count}, (_, i) => parts.get(i + 1)).join("").trim();
}

export function readVoiceCase(attemptDir: string, caseId: string) {
  const dir = voiceCaseDir(attemptDir, caseId);
  const batch = path.join(attemptDir, "batch");
  const scored = caseRows(path.join(batch, "quality", "turns.csv"), caseId);
  const recorded = caseRows(path.join(batch, "turn_results.csv"), caseId);
  const root = readJson<Capture>(path.join(dir, "voice.json"));
  const video = readJson<{tracks?: VideoTrack[]}>(path.join(dir, "capture-status.json"));
  const folders = new Map<number, string>();
  if (fs.existsSync(dir)) {
    for (const entry of fs.readdirSync(dir, {withFileTypes: true})) {
      if (entry.isDirectory() && /^turn-[1-9]\d*$/.test(entry.name)) folders.set(Number(entry.name.slice(5)), entry.name);
    }
    if (!folders.has(1) && (fs.existsSync(path.join(dir, "steps", "microphone.wav")) || root?.expected_text)) folders.set(1, "");
  }
  const captures = new Map(root?.rounds?.map((r, i) => [r.turn ?? i + 1, r]));
  const numbers = new Set([...recorded.keys(), ...scored.keys(), ...folders.keys(), ...captures.keys()]);
  const owners = new Map<string, number>();
  const turns = [...numbers].sort((a, b) => a - b).map(n => {
    const folder = folders.get(n);
    const turnDir = folder !== undefined ? path.join(dir, folder) : undefined;
    const meta = (turnDir && readJson<Capture>(path.join(turnDir, "voice.json"))) || captures.get(n);
    const raw = turnDir && readJson<Caption[]>(path.join(turnDir, "timeline.json"));
    const events = Array.isArray(raw) ? raw.filter(e => e && typeof e === "object") : [];
    const logEvents = events.slice();
    const originals = turnDir ? readOriginal(turnDir, logEvents) : undefined;
    const score = scored.get(n);
    const row = recorded.get(n);
    const captureReply = !meta?.match_status || meta.match_status === "matched" ? meta?.reply_text : undefined;
    const reply = score?.["已归属回复原文"] ?? captureReply;
    const interruptedCaption = !reply ? score?.["中断时字幕（仅复核）"] : undefined;
    const reviewReply = !reply && !interruptedCaption && meta?.match_status === "matched" ? captureReply : undefined;
    const inferredCaption = Boolean(reply && score?.["回复归属"]?.includes("推定"));
    const capturedAsr = meta?.asr_text || row?.["ASR原文"];
    return {
      n, barge: readBarge(meta?.barge), log: keyLog(logEvents, meta ?? {}, n, owners, originals),
      question: score?.["参考问句"] || meta?.expected_text || row?.["参考问句"], capturedAsr, scoredAsr: score?.["ASR 评分原文"],
      videoOffset: videoOffset(video?.tracks, folder, meta),
      diagnostics: observation(row), setup: meta?.window_diagnostics?.timing_log_setup,
      asrState: meta?.window_diagnostics?.asr_log || row?.["ASR日志状态"],
      reply, interruptedCaption, inferredCaption, reviewReply,
      captions: !reply && !reviewReply && !interruptedCaption && turnDir && typeof meta?.question_event_index === "number" && meta?.question_playback_completed !== false
        ? finalWindowCaption(logEvents, meta.question_event_index) : "",
      score, note: score?.["备注"] || row?.["说明"] || meta?.note,
      noise: typeof meta?.noise_mix?.assetName === "string" && Number.isFinite(meta.noise_mix.measuredSnrDb)
        && Number.isFinite(meta.noise_mix.gainDb) ? meta.noise_mix : undefined,
      mixed: turnDir && fs.existsSync(path.join(turnDir, "steps", "question.wav")) ? folder : undefined,
      status: row?.["测试执行"] || row?.["执行状态"], audio: turnDir && fs.existsSync(path.join(turnDir, "steps", "microphone.wav")) ? folder : undefined,
    };
  });
  const mos = turns.map(t => t.score?.[sessionMetric]).find(Boolean);
  return {turns, mos};
}
