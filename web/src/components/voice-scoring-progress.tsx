import type { VoiceScoringStatus } from "@/lib/voice-scoring";

export function VoiceScoringProgress({ status }: { status?: VoiceScoringStatus }) {
  if (!status) return null;
  return (
    <div className="space-y-2">
      {status.interrupted && (
        <div role="alert" className="rounded-lg border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900">
          <strong>{status.recovery ? "自动续算未完成" : "评分已中断"}</strong>
          <p>{status.played != null && status.processed != null && status.played > status.processed &&
            `已播放的问句中还有 ${status.played - status.processed} 轮未处理。`}
            请检查 Agent 的 quality/worker.log，任务结束后可用已上传的证据复算。</p>
        </div>
      )}
      {status.recovery && !status.interrupted && (
        <p role="status" className="text-sm">
          {status.recovery.state === "completed" ? "自动续算已完成" : "正在自动续算"}
          {status.recovery.previous != null && `，首次评分已处理 ${status.recovery.previous} 轮`}。设备无需重新播放。
        </p>
      )}
      {status.metricErrors && (
        <p className="text-sm text-destructive">指标计算异常 · {status.metricErrors.join("、")}。详见原始逐轮评分说明。</p>
      )}
      {status.planned ? (
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-muted-foreground">
          {(
            [
              ["完整播放", status.played, "bg-primary"],
              ["评分已处理", status.processed, "bg-emerald-600"],
            ] as const
          ).map(([label, n, color]) => (
            <div className="min-w-36 flex-1 space-y-1.5" key={label}>
              <p className="flex items-center justify-between gap-2">
                {label}
                <strong className="font-medium tabular-nums text-foreground">
                  {n ?? "—"} / {status.planned} 轮
                </strong>
              </p>
              <div aria-hidden className="h-1.5 overflow-hidden rounded-full bg-muted">
                <div
                  className={"h-full rounded-full " + color}
                  style={{ width: Math.min(100, (100 * (n ?? 0)) / status.planned!) + "%" }}
                />
              </div>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-sm tabular-nums">
          本批已播放 <strong>{status.played ?? "—"}</strong> 轮，评分已处理 <strong>{status.processed ?? "—"}</strong> 轮
        </p>
      )}
    </div>
  );
}
