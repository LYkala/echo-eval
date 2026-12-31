import type { qualityExtras } from "@/lib/voice-quality-extras";

export function VoiceSupplementary({ supplementary }: Pick<ReturnType<typeof qualityExtras>, "supplementary">) {
  if (!supplementary) return null;
  const { multi_output, first_phrase, soft_attack, transcribed, transcription_errors,
    content_scored, content_mean, content_errors } = supplementary;
  return (
    <section className="space-y-1 rounded-md border bg-background p-2 text-sm tabular-nums">
      <h4 className="font-semibold">补充录音证据</h4>
      {(multi_output > 0 || soft_attack > 0) && <>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {multi_output > 0 && <span>多条首播 {multi_output} 轮，其中首段可评 <strong>{first_phrase}</strong> 轮</span>}
          {soft_attack > 0 && <span>纯录音软起音片段可评 <strong>{soft_attack}</strong> 轮</span>}
        </div>
        <p className="text-xs text-muted-foreground">可评片段已计入片段 MOS 可送评数。实际出分和整段播完分别确认。</p>
      </>}
      {(transcribed > 0 || transcription_errors > 0) && <>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <span>本机独立转写 <strong>{transcribed}</strong> 轮</span>
          {transcription_errors > 0 && <span className="text-destructive">转写异常 {transcription_errors} 轮</span>}
          <span>独立内容均分（百分制）<strong>{content_mean?.toFixed(2) ?? "—"}</strong>，已评分 {content_scored} 轮</span>
          {content_errors > 0 && <span className="text-destructive">内容评分异常 {content_errors} 轮</span>}
        </div>
        <p className="text-xs text-muted-foreground">仅在缺少完整字幕时转写整段回复。结果单独统计，不计入设备 ASR、原文本均分或问答成功率。</p>
      </>}
    </section>
  );
}
