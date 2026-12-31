import { environmentCounts, replyCounts } from "./voice-recording";

function count(value: unknown, upper = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= upper;
}

function segmentCounts(value: unknown, expectedPlayed: unknown) {
  if (!value || typeof value !== "object") return;
  const { version, played, eligible, scored, mean, reset_eligible, errors } = value as Record<string, unknown>;
  if (version !== 1 || !count(played) || !played || (count(expectedPlayed) && played !== expectedPlayed)
      || !count(eligible, played) || !count(scored, eligible) || !count(reset_eligible, eligible)
      || !count(errors, eligible - scored)) return;
  if (scored === 0 ? mean !== null : typeof mean !== "number" || !Number.isFinite(mean) || mean < 1 || mean > 5) return;
  return { played, eligible, scored, mean: typeof mean === "number" ? mean : null, reset_eligible, errors };
}

function retryCounts(value: unknown) {
  if (!value || typeof value !== "object") return;
  const { attempted, recovered } = value as Record<string, unknown>;
  if (count(attempted) && count(recovered, attempted)) return { attempted, recovered };
}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function supplementaryCounts(value: unknown, expectedPlayed: unknown, segment: ReturnType<typeof segmentCounts>) {
  if (!record(value)) return;
  const { version, played, multi_output, first_phrase, soft_attack, transcribed, transcription_errors,
    content_scored, content_mean, content_errors } = value;
  // The clipper returns either a bounded first phrase or a soft attack, never both.
  const eligible = segment?.eligible ?? 0;
  if (version !== 1 || !count(played) || (expectedPlayed !== undefined && played !== expectedPlayed)
      || (segment && played !== segment.played) || !count(multi_output, played)
      || !count(first_phrase, multi_output) || !count(soft_attack, eligible - first_phrase)
      || !count(transcribed, played) || !count(transcription_errors, played - transcribed)
      || !count(content_scored, transcribed) || !count(content_errors, transcribed - content_scored)) return;
  if (content_scored === 0 ? content_mean !== null
      : typeof content_mean !== "number" || !Number.isFinite(content_mean) || content_mean < 0 || content_mean > 100) return;
  if (!multi_output && !soft_attack && !transcribed && !transcription_errors) return;
  return {
    played, multi_output, first_phrase, soft_attack, transcribed, transcription_errors,
    content_scored, content_mean: typeof content_mean === "number" ? content_mean : null, content_errors,
  };
}

function healthCounts(value: unknown, expectedPlayed: unknown, expectedProcessed: unknown) {
  if (!record(value)) return;
  const { version, played, processed, captured, measured, audio_only, models, issues } = value;
  if (version !== 1 || !count(played) || !count(processed, played)
      || (expectedPlayed !== undefined && played !== expectedPlayed)
      || (expectedProcessed !== undefined && processed !== expectedProcessed)
      || !count(captured, processed) || !count(measured, processed) || !count(audio_only, processed)
      || !record(models) || !record(issues)) return;
  // A turn can contribute multiple model items and belong to multiple review groups.
  const { scored, failed, reused } = models;
  const { capture, acoustic, response, scoring, insufficient } = issues;
  if (!count(scored) || !count(failed) || !count(reused) || !count(scored + failed + reused)
      || !count(capture, processed) || !count(acoustic, processed) || !count(response, processed)
      || !count(scoring, processed) || !count(insufficient, processed)) return;
  return {
    played, processed, captured, measured, audio_only,
    models: { scored, failed, reused },
    issues: { capture, acoustic, response, scoring, insufficient },
  };
}

const metrics = [
  ["asr", "设备 ASR 准确率", false, true],
  ["first_audio_ms", "录音首音时延", false, false],
  ["text", "设备回复内容分", true, true],
  ["transcription", "本机转写", false, false],
  ["transcript_content", "独立内容分", true, true],
  ["mos", "整段播报 MOS", true, true],
  ["segment_mos", "片段 MOS", true, true],
  ["e2e_mos", "整场 MOS", true, true],
] as const;

const reasonLabels = {
  outcome_unknown: "待查回执", disabled: "未启用", pending: "待处理",
  configuration_error: "配置异常", unsupported_audio: "音频格式不支持", error: "处理失败",
  invalid_result: "结果无效", missing_evidence: "证据不足", missing_question: "缺少参考问句",
  missing_transcription: "缺少转写", no_speech: "未检出持续语音", existing_reply: "已有回复",
  whole_reply: "已有整段录音", not_requested: "未请求",
};

function progressCounts(value: unknown, expectedPlayed: unknown) {
  if (!record(value) || value.version !== 1 || !record(value.metrics)) return;
  const { played } = value;
  if (!count(played) || !played || (expectedPlayed !== undefined && expectedPlayed !== played)) return;
  const rows = [];
  let unconfirmed = 0;
  for (const [key, label, model, grading] of metrics) {
    const metric = value.metrics[key];
    if (!record(metric)) continue;
    const { total, eligible, submitted, scored, zero, failed, reused, skipped, disabled, pending, reasons } = metric;
    if (!count(total, played) || !total || (key !== "e2e_mos" && total !== played)
        || !count(eligible, total) || !count(submitted, model ? eligible : 0) || !count(scored, eligible)
        || !count(zero, scored) || !count(reused, scored) || !count(failed, total) || !count(skipped, total)
        || !count(disabled, total) || !count(pending, total) || !record(reasons)
        || scored + failed + skipped + disabled + pending !== total) continue;
    const notes = [];
    let accounted = 0;
    for (const [code, title] of Object.entries(reasonLabels)) {
      const n = reasons[code];
      if (!count(n, total - scored - accounted) || !n) continue;
      if (code === "outcome_unknown" && (!model || n > failed)) continue;
      notes.push(title + " " + n);
      accounted += n;
      if (code === "outcome_unknown") unconfirmed += n;
    }
    if (accounted < total - scored) notes.push("其他 " + (total - scored - accounted));
    rows.push({ label, model, grading, total, eligible, submitted, scored, zero, failed, reused,
      skipped, disabled, pending, reasons: notes });
  }
  if (rows.length) return { rows, unconfirmed };
}

// The replay API also uses this allowlist. Retries span all metrics, independent of clip availability.
export function qualityExtras(summary: {
  segment_mos?: unknown; metric_retries?: unknown; platform_health?: unknown; processed_played_rounds?: unknown;
  supplementary?: unknown; reply_audio?: unknown; environment?: unknown; metric_progress?: unknown;
}, played?: unknown) {
  const segment = segmentCounts(summary.segment_mos, played);
  const retries = retryCounts(summary.metric_retries);
  const health = healthCounts(summary.platform_health, played, summary.processed_played_rounds);
  const supplementary = supplementaryCounts(summary.supplementary, played ?? health?.played, segment);
  const expected = played ?? health?.played ?? segment?.played;
  const recording = replyCounts(summary.reply_audio, expected);
  const environment = environmentCounts(summary.environment, expected ?? recording?.played);
  const metricProgress = progressCounts(summary.metric_progress, expected ?? recording?.played ?? environment?.played);
  return {
    ...(segment && { segment }), ...(retries && { retries }), ...(health && { health }),
    ...(supplementary && { supplementary }),
    ...(recording && { recording }), ...(environment && { environment }),
    ...(metricProgress && { metricProgress }),
  };
}
