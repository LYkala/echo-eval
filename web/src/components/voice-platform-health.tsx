import type { qualityExtras } from "@/lib/voice-quality-extras";

const checks = [
  ["capture", "采集异常", "核对实际播放的问句、麦克风录音和混噪文件校验结果。"],
  ["acoustic", "录音或环境风险", "回听麦克风录音，检查音量、底噪和现场干扰。"],
  ["response", "设备回复待复核", "回听问句后的录音，确认是否有可辨识的回复。有设备首播记录时可对照复核。"],
  ["scoring", "评分异常", "查看逐轮计算结果、评分配置和模型请求的失败记录。"],
  ["insufficient", "证据不足", "核对逐轮证据是否上传齐全，再判断能否补算。"],
] as const;

function Rate({ label, value, total, unit }: { label: string; value: number; total: number; unit: string }) {
  return <div>
    <dt className="text-xs text-muted-foreground">{label}</dt>
    <dd className="flex flex-wrap items-baseline gap-x-2">
      <strong>{total ? (value * 100 / total).toFixed(1) + "%" : "—"}</strong>
      {total > 0 && <span className="text-xs text-muted-foreground">{value} / {total} {unit}</span>}
    </dd>
  </div>;
}

export function VoicePlatformHealth({ health }: Pick<ReturnType<typeof qualityExtras>, "health">) {
  if (!health) return null;
  const { played, processed, captured, measured, audio_only, models, issues } = health;
  const requested = models.scored + models.failed;
  const review = checks.filter(([key]) => issues[key] > 0);
  return (
    <section className="space-y-2 rounded-lg border bg-muted/30 p-3 text-sm tabular-nums">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h4 className="font-semibold">平台健康</h4>
        <span className="text-xs text-muted-foreground">已播 {played} 轮，已处理 {processed} 轮</span>
        {audio_only > 0 && <span className="text-xs">其中仅录音 {audio_only} 轮</span>}
      </div>
      <dl className="grid gap-2 rounded-md border bg-background p-2 sm:grid-cols-3">
        <Rate label="采集完整率" value={captured} total={processed} unit="轮" />
        <Rate label="单轮指标覆盖率" value={measured} total={processed} unit="轮" />
        <Rate label="模型出分率" value={models.scored} total={requested} unit="项" />
      </dl>
      <p className="text-xs text-muted-foreground">
        {requested ? `已请求但未出分 ${models.failed} 项。` : "无模型请求记录。"}
        {models.reused > 0 && <>另沿用历史 CSV 成绩 {models.reused} 项。</>}
        低分不算平台异常，覆盖率不代表问答成功率。
      </p>
      {review.length > 0 && <details className="text-xs">
        <summary className="cursor-pointer leading-5">
          排查建议（同一轮可有多条线索） · {review.map(([key, label]) => label + " " + issues[key] + " 轮").join(" · ")}
        </summary>
        <ul className="mt-1 space-y-1 text-muted-foreground">
          {review.map(([key, label, hint]) => <li key={key}><strong>{label}</strong>　{hint}</li>)}
        </ul>
      </details>}
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">统计口径</summary>
        <p className="mt-1">前两项仅统计已处理的已播轮。采集完整要求实际问句和麦克风录音均完整，混噪还需通过摘要校验。至少有一项有效单轮指标即算覆盖，含片段 MOS，不含整场 MOS。</p>
        <p className="mt-1">模型出分率按有请求记录的评分项计算，含整场评分和命中本地缓存的原请求。跳过项、调用前的配置错误和沿用的历史 CSV 成绩不计入分母。</p>
      </details>
    </section>
  );
}
