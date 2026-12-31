import type { qualityExtras } from "@/lib/voice-quality-extras";

type Props = Pick<ReturnType<typeof qualityExtras>, "recording" | "environment">;

export function VoiceRecordingSummary({ recording, environment }: Props) {
  if (!recording && !environment) return null;
  return (
    <section className="space-y-2 rounded-lg border p-3 text-sm tabular-nums">
      <h4 className="font-semibold">回复录音与现场环境</h4>
      {recording && <div className="space-y-1">
        <dl className="flex flex-wrap gap-x-5 gap-y-1">
          {recording.items.map(({ label, count }) => (
            <div key={label} className="flex gap-1.5"><dt>{label}</dt><dd className="font-medium">{count} 轮</dd></div>
          ))}
        </dl>
        <p className="text-xs text-muted-foreground">
          已播 {recording.played} 轮。录音边界不代表设备播完，待复核候选不计入可评分整段。
        </p>
      </div>}
      {environment && <div className="space-y-1">
        <p>现场诊断 {environment.analyzed} / {environment.played} 轮
          <span className={environment.warning ? "font-medium text-amber-700 dark:text-amber-400" : ""}>
            {" · "}告警 {environment.warning} 轮</span>
          {environment.partial > 0 && <> · 部分可测 {environment.partial} 轮</>}
          {environment.unavailable > 0 && <> · 无法诊断 {environment.unavailable} 轮</>}
        </p>
        {environment.baseline != null ? <p className="text-xs text-muted-foreground">
          首个有效底噪 {environment.baseline} dBFS
          {environment.baselineCount != null && <> · 可测底噪 {environment.baselineCount} 轮</>}
          {" · "}较基线升高至少 6 dB 的有 {environment.noiseRise} 轮
        </p> : <p className="text-xs text-muted-foreground">无有效底噪基线，无法比较底噪变化。</p>}
        {environment.items.length > 0 && <p className="text-xs text-muted-foreground">
          {environment.items.map(item => item.label + " " + item.count + " 轮").join(" · ")}。同轮可有多项，具体时段见逐轮录音。
        </p>}
      </div>}
    </section>
  );
}
