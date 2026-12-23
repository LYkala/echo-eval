import type { JobLatency } from "@/lib/job-path-latency";
import type { MeasuredPath } from "@/lib/secperf-path";

const stats = [
  { key: "meanMs", label: "平均" },
  { key: "p50Ms", label: "P50" },
  { key: "p90Ms", label: "P90" },
] as const;

export function PathLatencyValues({ metrics, path, loading = false, showWss = false, showAsrToWss = false }: {
  metrics?: JobLatency;
  path: MeasuredPath;
  loading?: boolean;
  showWss?: boolean;
  showAsrToWss?: boolean;
}) {
  const voice = metrics?.control.deviceVoice[path];
  const text = metrics?.control.deviceText[path];
  const includeWss = showWss && path === "slow";
  const controlEndLabel = metrics?.controlEndEvent === "action_start" ? "终点为目标动作开始"
    : metrics?.controlEndEvent === "action_end" ? "终点为目标 API 返回" : undefined;
  const rows = [
    { label: "端到端", metric: metrics?.control.endToEnd[path], title: controlEndLabel },
    { label: "ASR 尾字", metric: metrics?.asrTailByPath[path] },
    ...(voice?.count && text?.count ? [
      { label: "端侧操控（语音）", metric: voice, title: controlEndLabel },
      { label: "端侧操控（文字）", metric: text, title: controlEndLabel },
    ] : [{ label: "端侧操控", metric: voice?.count ? voice : text, title: controlEndLabel }]),
    ...(showAsrToWss && path === "slow" ? [{
      label: "ASR 终稿 → WSS 写出", metric: metrics?.asrToWssWrite,
      title: "从同一轮 ASR FINAL 到 TaskAssignment 的 TX_WRITTEN，统计所有具备有效配对的语料。",
    }] : []),
    ...(includeWss ? [{
      label: "WSS 写出 → 首条业务输出", metric: metrics?.wssFirstOutput,
      title: "从写出 TaskAssignment 到收到同一会话的首条 UserOutput。缺少有效端侧操控时延的语料不参与统计。",
    }] : []),
  ];

  return (
    <div className="overflow-x-auto text-xs tabular-nums">
      {metrics?.verdictsUnavailable && <p role="status" className="text-amber-800">逐句判定加载失败，操控时延和 WSS 首条业务输出时延统计不完整，请刷新重试。</p>}
      <table className="w-full text-right" aria-label={path === "fast" ? "实测快路径时延（秒）" : "实测慢路径时延（秒）"}>
        <thead className="text-muted-foreground">
          <tr>
            <th scope="col" className="min-w-16 pb-1 text-left font-medium">时延（秒）</th>
            {stats.map(({ key, label }) => <th key={key} scope="col" className="w-[20%] pb-1 pl-2 font-medium">{label}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border/60">
          {rows.map(({ label, metric, title }) => (
            <tr key={label} title={title}>
              <th scope="row" className="py-1 text-left font-normal">
                {label}
                {metric?.count ? <span className="ml-1 inline-block whitespace-nowrap text-[11px] text-muted-foreground">{metric.count} 句</span> : null}
              </th>
              {stats.map(({ key }) => {
                const ms = metric?.[key];
                return <td key={key} className="whitespace-nowrap py-1 pl-2 font-semibold">
                  {ms != null ? (ms / 1000).toFixed(3) : loading ? "…" : "—"}
                </td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {includeWss && !!metrics?.wssFirstOutput?.statusOnlyCount && (
        <p className="mt-1 text-muted-foreground">另有 {metrics.wssFirstOutput.statusOnlyCount} 句仅收到任务状态，WSS 首条业务输出时延留空。</p>
      )}
    </div>
  );
}
