// Reports come from different Agent versions. Keep the replay API and the
// client player limited to the fields that this dashboard actually uses.
const clips = {
  whole: "整段可用", review: "候选待复核", segment: "仅片段可用", onset: "仅定位首音",
  quiet: "未检出持续语音", uncertain: "归属或边界待核", unavailable: "录音不可用",
};
const captures = { complete: "采集完成", truncated: "可能截断", failed: "采集失败", unknown: "采集状态未知" };
const endings = { confirmed: "设备确认播完", interrupted: "有打断标记", unknown: "设备播完未确认" };
const environments = { ok: "已检查", warning: "有告警", partial: "部分可测", unavailable: "无法诊断" };
const issues = {
  clipping: "输入触顶", dropout: "疑似断流", silent_input: "输入静音", overlap: "疑似重叠",
  echo: "疑似回声", low_contrast: "问句与底噪电平接近", multiple: "多段声音",
  interference: "疑似干扰", quiet: "未检出持续语音", unverified_output: "有首播但录音未确认",
};

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function count(value: unknown, max = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= max;
}

function level(value: unknown, min = -160, max = 0) {
  return typeof value === "number" && Number.isFinite(value) && value >= min && value <= max ? value : undefined;
}

function known(map: Record<string, string>, key: unknown) {
  return typeof key === "string" && Object.hasOwn(map, key) ? map[key] : undefined;
}

function groups(input: unknown, labels: Record<string, string>, max: number) {
  if (!record(input)) return;
  const entries = [];
  for (const [key, label] of Object.entries(labels)) {
    if (!Object.hasOwn(input, key)) continue;
    const n = input[key];
    if (!count(n, max)) return;
    if (n) entries.push({ label, count: n });
  }
  return entries;
}

export function replyCounts(value: unknown, expected: unknown) {
  if (!record(value) || value.version !== 1) return;
  const { played, counts } = value;
  if (!count(played) || !played || (expected !== undefined && expected !== played)) return;
  const items = groups(counts, clips, played);
  if (items && items.reduce((sum, item) => sum + item.count, 0) === played) return { played, items };
}

export function environmentCounts(value: unknown, expected: unknown) {
  if (!record(value) || value.version !== 1) return;
  const { played, analyzed, warning, partial, unavailable, baseline_dbfs, noise_rise, baseline_count } = value;
  if (!count(played) || !played || (expected !== undefined && expected !== played)
      || !count(analyzed, played) || !count(unavailable, played) || analyzed + unavailable !== played
      || !count(warning, analyzed) || !count(partial, analyzed - warning) || !count(noise_rise, analyzed)) return;
  const items = groups(value.issues, issues, played);
  const baseline = level(baseline_dbfs);
  if (!items || (noise_rise > 0 && baseline === undefined)) return;
  if (baseline_count !== undefined && (!count(baseline_count, analyzed) || noise_rise > Math.max(0, baseline_count - 1)
      || !!baseline_count !== (baseline !== undefined))) return;
  return { played, analyzed, warning, partial, unavailable, baseline, noiseRise: noise_rise, baselineCount: baseline_count, items };
}

function column(text?: string) {
  if (!text || text.length > 32768) return;
  try {
    const data: unknown = JSON.parse(text);
    if (record(data) && data.version === 1) return data;
  } catch { /* Old or incomplete reports should retain the original player. */ }
}

function note(value: unknown) {
  return typeof value === "string" ? value.slice(0, 320).trim() : "";
}

function interval(data: Record<string, unknown>) {
  const { start_ms: start, end_ms: end } = data;
  if (count(start, 3600000) && count(end, 3600000) && start < end) return { start, end };
}

function replyDetails(data?: Record<string, unknown>) {
  if (!data) return;
  const status = known(clips, data.status);
  const capture = known(captures, data.capture_status);
  const ending = known(endings, data.reply_end);
  if (!status || !capture || !ending) return;
  const range = data.source === "microphone.wav" ? interval(data) : undefined;
  const span = range && range.end - range.start;
  const active = span && count(data.active_ms, span) ? data.active_ms : undefined;
  const tail = range && count(data.tail_quiet_ms, 3600000) ? data.tail_quiet_ms : undefined;
  const onset = data.status === "onset" && data.source === "microphone.wav" && count(data.start_ms, 3600000)
    ? data.start_ms : undefined;
  const intervals = range && Array.isArray(data.intervals) ? data.intervals.slice(0, 32).flatMap(item => {
    const part = record(item) && interval(item);
    return part && part.start >= range.start && part.end <= range.end ? [part] : [];
  }) : [];
  return { status, capture, ending, reason: note(data.reason), range, span, active, tail, onset, intervals,
    review: data.status === "review" };
}

function environmentDetails(data?: Record<string, unknown>) {
  if (!data) return;
  const status = known(environments, data.status);
  if (!status) return;
  const events = Array.isArray(data.events) ? data.events.slice(0, 32).flatMap(item => {
    if (!record(item)) return [];
    const label = known(issues, item.code);
    const range = interval(item);
    return label && range ? [{ label: note(item.label) || label, advice: note(item.advice), range }] : [];
  }) : [];
  return {
    status, warning: data.status === "warning", reason: note(data.reason), events,
    noise: level(data.noise_dbfs), question: level(data.question_dbfs),
    contrast: level(data.contrast_db, -160, 160), clipped: level(data.clipped_pct, 0, 100),
  };
}

export function recordingDetails(row?: Record<string, string>) {
  const reply = replyDetails(column(row?.["回复录音证据 JSON"]));
  const environment = environmentDetails(column(row?.["现场环境诊断 JSON"]));
  if (reply || environment) return { reply, environment };
}
