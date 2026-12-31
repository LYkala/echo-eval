import type { qualityExtras } from "@/lib/voice-quality-extras";

export function VoiceMetricProgress({ metricProgress }: Pick<ReturnType<typeof qualityExtras>, "metricProgress">) {
  if (!metricProgress) return null;
  const { rows, unconfirmed } = metricProgress;
  return (
    <section className="space-y-1 text-sm">
      {unconfirmed > 0 && <p role="alert" className="rounded border border-amber-500/50 p-2">
        {unconfirmed} 项评分待查回执。请先核对模型请求记录，避免重复送评和计费。
      </p>}
      <details>
        <summary className="cursor-pointer font-medium">逐项计算与送评明细</summary>
        <div className="mt-2 overflow-auto rounded border">
          <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
            <caption className="sr-only">各指标适用、已完成和未完成数量</caption>
            <thead className="bg-muted/30">
              <tr>{["指标", "适用", "可评", "送评", "实得", "零分", "复用", "失败", "跳过", "未启用", "待处理"]
                .map(label => <th key={label} scope="col" className="p-2 first:text-left">{label}</th>)}</tr>
            </thead>
            <tbody>{rows.map(row => <tr key={row.label} className="border-t">
              <th scope="row" className="p-2 text-left font-medium">{row.label}</th>
              <td className="p-2">{row.total}</td>
              <td className="p-2">{row.eligible}</td>
              <td className="p-2">{row.model ? row.submitted : "—"}</td>
              <td className="p-2 font-semibold">{row.scored}</td>
              <td className="p-2">{row.grading ? row.zero : "—"}</td>
              <td className="p-2">{row.reused}</td>
              <td className={row.failed ? "p-2 font-semibold text-destructive" : "p-2"}>{row.failed}</td>
              <td className="p-2">{row.skipped}</td>
              <td className="p-2">{row.disabled}</td>
              <td className="p-2">{row.pending}</td>
            </tr>)}</tbody>
          </table>
        </div>
        <div className="mt-2 space-y-1 text-xs text-muted-foreground">
          <p>整场 MOS 按场统计，其余按轮。送评统计本次提交的项目，同项重试只算一次。实得包含有效零分和复用结果。本机转写按取得文字计数，准确性需另行核验。</p>
          {rows.map(row => row.reasons.length > 0 && <p key={row.label}>
            <strong>{row.label}</strong>　{row.reasons.join(" · ")}
          </p>)}
        </div>
      </details>
    </section>
  );
}
