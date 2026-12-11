import type { VoiceScoringStatus } from "@/lib/voice-scoring";

export function VoiceScoringProgress({ status }: { status?: VoiceScoringStatus }) {
  if (!status) return null;
  return <div className="space-y-2">
    {status.interrupted && <div role="alert" className="rounded-lg border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900">
      <strong>评分已中断</strong>
      <p>本批次的指标可能不完整。已采集的录音和日志仍可用于补评，请检查 Agent 上本批次的 quality/worker.log。</p>
    </div>}
    <p className="text-sm tabular-nums">
      本批已播放 <strong>{status.played ?? "—"}</strong> 轮，评分已处理 <strong>{status.processed ?? "—"}</strong> 轮
    </p>
  </div>;
}
