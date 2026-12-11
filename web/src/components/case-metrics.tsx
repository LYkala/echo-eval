"use client";

import { Badge } from "@/components/ui/badge";
import { AudioLines, Timer, Waves } from "lucide-react";
import { CaseActualPaths } from "@/components/case-execution-details";
import { SecPerfCloudStatus } from "@/components/secperf-cloud-status";
import { formatBeijingLog, formatBeijingTime, parseBeijingTimestamp } from "@/lib/beijing-time";
import type { CloudSecperfEvidence } from "@/lib/secperf-cloud-types";

type AsrUtterance = {
  index?: number;
  spoken_text?: string;
  recognized_text?: string;
  passed?: boolean;
  reason?: string;
};

type LatencyUtterance = {
  index?: number;
  text?: string;
  status?: string;
  latency_sec?: number | null;
  action_frame?: string;
  actual_path?: "fast" | "slow" | null;
  start_at?: string;
  end_event?: string;
  action_started_at?: string | null;
  action_ended_at?: string | null;
  match_source?: string;
  asr_text?: string;
  error?: string;
  cloud?: CloudSecperfEvidence | null;
};

type MosUtterance = {
  index?: number;
  status?: string;
  mos?: number | null;
  reason?: string;
};

type AsrSummary = {
  enabled?: boolean;
  total?: number;
  passed?: number;
  failed?: number;
  accuracy?: number | null;
  utterances?: AsrUtterance[];
};

type LatencySummary = {
  enabled?: boolean;
  mode?: string;
  start_event?: string;
  end_event?: string;
  total?: number;
  measured?: number;
  no_action?: number;
  mean_sec?: number | null;
  utterances?: LatencyUtterance[];
};

const latencyStatuses: Record<string, string> = {
  action_before_start: "动作早于起点",
  no_action_end: "未匹配到目标动作结束日志",
  no_trace: "未匹配到语料日志",
  ambiguous_trace: "匹配到多条日志",
  log_unavailable: "日志读取失败",
  invalid_clock: "设备时间无效",
  skipped: "时延统计已关闭",
};

function displayLatencyTime(iso?: string | null) {
  if (!iso || !Number.isFinite(parseBeijingTimestamp(iso))) return "—";
  return (
    <time dateTime={iso} title={`${formatBeijingTime(iso, { milliseconds: true, preserveFraction: true })}（北京时间）`}>
      {formatBeijingTime(iso, { date: false, milliseconds: true })}
    </time>
  );
}

type MosSummary = {
  enabled?: boolean;
  total?: number;
  scored?: number;
  na?: number;
  mean_mos?: number | null;
  utterances?: MosUtterance[];
};

function pct(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return `${(Number(n) * 100).toFixed(1)}%`;
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="min-w-0 rounded-lg border bg-muted/60 px-3 py-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-lg font-semibold tabular-nums">{value}</div>
    </div>
  );
}

export function CaseMetricsPanels({
  asr,
  latency,
  mos,
  asrFrames,
  mosAudios,
}: {
  asr?: AsrSummary | null;
  latency?: LatencySummary | null;
  mos?: MosSummary | null;
  asrFrames?: { name: string; url: string }[];
  mosAudios?: { name: string; url: string }[];
}) {
  const showAsr = asr && (asr.enabled !== false || (asr.total ?? 0) > 0);
  const showLat = latency && (latency.enabled !== false || (latency.total ?? 0) > 0);
  const fromSecperf = latency?.mode === "secperf";
  const startsBeforeBroadcast = latency?.start_event === "text_broadcast_start";
  const startsAfterBroadcast = latency?.start_event === "text_broadcast_return";
  const textBroadcast = startsBeforeBroadcast || startsAfterBroadcast;
  const startsAfterPlayback = latency?.start_event === "voice_playback_end";
  const endEvent = latency?.end_event ?? latency?.utterances?.find((row) => row.end_event)?.end_event;
  const latencyTarget = fromSecperf
    ? `${endEvent === "action_end" ? "目标动作接口调用结束" : "目标动作开始"}（北京时间）`
    : "画面首变";
  const latencyReference = textBroadcast
    ? `广播${startsBeforeBroadcast ? "发送前" : "返回后"}读取 S50 时间 → ${latencyTarget}`
    : fromSecperf && startsAfterPlayback ? `播放结束后读取 S50 时间 → ${latencyTarget}`
    : fromSecperf ? "S50 SecPerf · 北京时间" : "说完 → 画面首变（忽略底部文字）";
  const showMos = mos && (mos.enabled !== false || (mos.total ?? 0) > 0);
  if (!showAsr && !showLat && !showMos) {
    return (
      <p className="rounded-xl border bg-card px-5 py-4 text-sm text-muted-foreground">
        暂无 ASR / 时延 / MOS 数据（可能未启用或用例尚未写完指标文件）。
      </p>
    );
  }

  return (
    <div className="min-w-0 space-y-5">
      {showAsr ? (
        <section className="min-w-0 space-y-3 rounded-xl border bg-card p-4 shadow-sm sm:p-5">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold"><AudioLines className="size-4 text-primary" aria-hidden="true" />ASR 准确率</h2>
            <span className="text-xs text-muted-foreground">与 GUI 成功率互不影响</span>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat label="准确率" value={pct(asr.accuracy)} />
            <Stat label="通过句" value={asr.passed ?? 0} />
            <Stat label="失败句" value={asr.failed ?? 0} />
            <Stat label="总句数" value={asr.total ?? 0} />
          </div>
          <ul className="divide-y">
            {(asr.utterances || []).map((u, i) => (
              <li key={i} className="px-1 py-2.5 text-sm [overflow-wrap:anywhere]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">第 {u.index ?? i + 1} 句</span>
                  {u.passed ? (
                    <Badge variant="pass">一致</Badge>
                  ) : (
                    <Badge variant="fail">不一致</Badge>
                  )}
                </div>
                <div className="mt-1 text-muted-foreground">
                  播报：{u.spoken_text || "—"}
                  <span className="mx-1.5 opacity-40">→</span>
                  识别：{u.recognized_text || "—"}
                </div>
                {u.reason ? <div className="mt-0.5 text-xs text-muted-foreground">{u.reason}</div> : null}
              </li>
            ))}
          </ul>
          {asrFrames && asrFrames.length > 0 ? (
            <div className="space-y-2">
              <p className="text-xs text-muted-foreground">ASR / 句后截屏（{asrFrames.length}）</p>
              <div className="flex gap-2 overflow-x-auto pb-1">
                {asrFrames.slice(0, 16).map((f) => (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    key={f.url}
                    src={f.url}
                    alt={f.name}
                    loading="lazy"
                    className="h-28 w-auto shrink-0 rounded border bg-black/5 object-contain"
                    title={f.name}
                  />
                ))}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      {showLat ? (
        <section className="min-w-0 space-y-3 rounded-xl border bg-card p-4 shadow-sm sm:p-5">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold">
              <Timer className="size-4 text-primary" aria-hidden="true" />
              {fromSecperf ? "时延与实际执行类型" : textBroadcast ? "文字指令时延" : "端到端时延"}
            </h2>
            <span className="text-xs text-muted-foreground">
              {latencyReference}
            </span>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat
              label="平均时延"
              value={
                latency.mean_sec === null || latency.mean_sec === undefined
                  ? "—"
                  : `${Number(latency.mean_sec).toFixed(fromSecperf ? 3 : 1)}s`
              }
            />
            <Stat label="已测到" value={latency.measured ?? 0} />
            <Stat label={fromSecperf ? "未见目标动作" : "无操控"} value={latency.no_action ?? 0} />
            <Stat label="总句数" value={latency.total ?? 0} />
          </div>
          <ul className="divide-y">
            {(latency.utterances || []).map((u, i) => (
              <li key={i} className="px-1 py-2.5 text-sm [overflow-wrap:anywhere]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">第 {u.index ?? i + 1} 句 {u.text || ""}</span>
                  {fromSecperf ? <CaseActualPaths paths={u.actual_path ? [u.actual_path] : []} /> : null}
                  {u.status === "measured" ? (
                    <Badge variant="pass">{u.latency_sec != null ? `${u.latency_sec}s` : "已测"}</Badge>
                  ) : u.status === "no_action" ? (
                    <Badge variant="secondary">{fromSecperf ? "未见目标动作" : "无操控"}</Badge>
                  ) : (
                    <Badge variant="secondary">
                      {latencyStatuses[u.status || ""] || u.status || "—"}
                      {u.latency_sec != null ? ` · ${u.latency_sec}s` : ""}
                    </Badge>
                  )}
                  {fromSecperf && u.match_source === "asr_window" ? (
                    <Badge variant="secondary">按时间窗口关联</Badge>
                  ) : null}
                </div>
                {fromSecperf ? (
                  <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
                    <span>起点 {displayLatencyTime(u.start_at)}</span>
                    <span>终点 {displayLatencyTime((u.end_event ?? latency.end_event) === "action_end" ? u.action_ended_at : u.action_started_at)}</span>
                    {u.error ? <span className="break-all">{formatBeijingLog(u.error)}</span> : null}
                  </div>
                ) : null}
                {fromSecperf && u.match_source === "asr_window" && u.asr_text ? (
                  <div className="mt-0.5 text-xs text-muted-foreground">日志转写 {u.asr_text}</div>
                ) : null}
                {u.cloud && <div className="mt-2"><SecPerfCloudStatus evidence={u.cloud} /></div>}
                {u.action_frame ? (
                  <div className="mt-0.5 text-xs text-muted-foreground">首变帧：{u.action_frame}</div>
                ) : null}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {showMos ? (
        <section className="min-w-0 space-y-3 rounded-xl border bg-card p-4 shadow-sm sm:p-5">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold"><Waves className="size-4 text-primary" aria-hidden="true" />TTS MOS</h2>
            <span className="text-xs text-muted-foreground">主机麦 · 无回复记 N/A</span>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat
              label="平均 MOS"
              value={
                mos.mean_mos === null || mos.mean_mos === undefined
                  ? "—"
                  : Number(mos.mean_mos).toFixed(1)
              }
            />
            <Stat label="已评分" value={mos.scored ?? 0} />
            <Stat label="N/A" value={mos.na ?? 0} />
            <Stat label="总句数" value={mos.total ?? 0} />
          </div>
          <ul className="divide-y">
            {(mos.utterances || []).map((u, i) => (
              <li key={i} className="px-1 py-2.5 text-sm [overflow-wrap:anywhere]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">第 {u.index ?? i + 1} 句</span>
                  {u.status === "scored" ? (
                    <Badge variant="pass">MOS {u.mos ?? "—"}</Badge>
                  ) : u.status === "no_speech" ? (
                    <Badge variant="secondary">N/A</Badge>
                  ) : (
                    <Badge variant="secondary">{u.status || "—"}</Badge>
                  )}
                </div>
                {u.reason ? <div className="mt-0.5 text-xs text-muted-foreground">{u.reason}</div> : null}
              </li>
            ))}
          </ul>
          {mosAudios && mosAudios.length > 0 ? (
            <div className="space-y-2">
              <p className="text-xs text-muted-foreground">MOS 录音</p>
              <ul className="space-y-2">
                {mosAudios.map((a) => (
                  <li key={a.url} className="flex flex-wrap items-center gap-3 text-sm">
                    <span className="text-muted-foreground">{a.name}</span>
                    <audio controls preload="none" src={a.url} className="h-8 max-w-full" />
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

/** Compact one-line chips for case lists. */
export function MetricsChips({
  metrics,
}: {
  metrics?: {
    asr_accuracy?: number | null;
    asr_passed?: number;
    asr_total?: number;
    latency_mean_sec?: number | null;
    latency_no_action?: number;
    actual_paths?: Array<"fast" | "slow">;
    mos_mean?: number | null;
    mos_na?: number;
  } | null;
}) {
  if (!metrics) return null;
  const parts: string[] = [];
  if (metrics.asr_total != null && metrics.asr_total > 0) {
    parts.push(
      `ASR ${
        metrics.asr_accuracy != null
          ? `${(Number(metrics.asr_accuracy) * 100).toFixed(0)}%`
          : `${metrics.asr_passed ?? 0}/${metrics.asr_total}`
      }`
    );
  }
  if (metrics.latency_mean_sec != null) {
    parts.push(`时延 ${Number(metrics.latency_mean_sec).toFixed(metrics.actual_paths ? 3 : 1)}s`);
  } else if ((metrics.latency_no_action ?? 0) > 0) {
    parts.push(metrics.actual_paths ? "时延 未见目标动作" : "时延 无操控");
  }
  if (metrics.mos_mean != null) {
    parts.push(`MOS ${Number(metrics.mos_mean).toFixed(1)}`);
  } else if ((metrics.mos_na ?? 0) > 0) {
    parts.push("MOS N/A");
  }
  if (!parts.length) return null;
  return <span className="text-xs text-muted-foreground">{parts.join(" · ")}</span>;
}
