import type { qualityExtras } from "@/lib/voice-quality-extras";

export function VoiceSegmentMos({ segment, retries }: ReturnType<typeof qualityExtras>) {
  if (!segment && !retries?.attempted) return null;
  return (
    <div className="space-y-1 rounded-md border bg-background p-2 tabular-nums">
      {segment && <>
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <strong>片段 MOS · 均值 {segment.mean?.toFixed(2) ?? "—"}</strong>
          <span>已评分 / 可送评 <strong>{segment.scored} / {segment.eligible}</strong> 轮</span>
          <span>其中重建会话后可送评 {segment.reset_eligible} 轮</span>
          {segment.errors > 0 && <span className="text-destructive">评分异常 {segment.errors} 轮</span>}
        </div>
        <p className="text-xs text-muted-foreground">
          仅评价录音片段的音质，单独统计，不计入 TTS 播报 MOS、整场端到端 MOS 或问答成功率。
        </p>
      </>}
      {retries && retries.attempted > 0 && <p>
        本次报告 · 单项重试 {retries.attempted} 项，成功 {retries.recovered} 项
      </p>}
    </div>
  );
}
