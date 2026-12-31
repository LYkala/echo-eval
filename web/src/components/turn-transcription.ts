function stateLabel(status: string) {
  switch (status) {
    case "skipped": return "已跳过";
    case "pending": return "待处理";
    case "configuration_error": return "配置异常";
    case "unsupported_audio": return "不支持此音频";
    case "error": return "处理异常";
    default: return "状态未知";
  }
}

// Keep local reply recognition separate from device ASR and attributed subtitles.
export function turnTranscription(row?: Record<string, string>) {
  if (!row) return;
  const status = row["本机转写状态"]?.trim();
  const content = row["独立内容状态"]?.trim();
  if (!status && !content) return;
  const text = status === "transcribed" ? row["独立转写正文"]?.trim() : undefined;
  const raw = row["独立内容分（百分制）"]?.trim();
  const score = raw && /^\d+(?:\.\d+)?$/.test(raw) ? Number(raw) : NaN;
  return {
    status: text ? "已转写" : status === "transcribed" ? "缺少转写正文" : stateLabel(status),
    text, note: row["独立转写说明"]?.trim(),
    content: content === "scored" ? (text && score >= 0 && score <= 100 ? score.toFixed(2) + " / 100" : "成绩无效")
      : content ? stateLabel(content) : "未评分",
  };
}
