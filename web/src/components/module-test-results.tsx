"use client";

import { useEffect, useState, type ComponentProps } from "react";
import { CaseMetricsPanels } from "@/components/case-metrics";
import { PathLatencyValues } from "@/components/path-latency-values";
import { ScreenshotPreview } from "@/components/screenshot-preview";
import type { JobCaseStatus } from "@/lib/job-case-status";
import type { JobLatency } from "@/lib/job-path-latency";
import type { JobStatus } from "@/lib/jobs";
import type { moduleCaseEvidence, moduleEvaluation } from "@/lib/module-evaluation";

export type ModuleEvaluation = ReturnType<typeof moduleEvaluation>;
export const evaluationLabel: Record<JobStatus | "scheduled", string> = {
  scheduled: "待调度",
  queued: "等待 Agent 领取", running: "正在评测", passed: "评测完成", failed: "评测完成（含失败）", error: "评测异常", cancelled: "已停止",
};
export const caseLabel: Record<JobCaseStatus, string> = {
  pending: "待执行", running: "执行中", passed: "通过", failed: "失败", error: "异常", skipped: "跳过", cancelled: "已停止",
};

const verdictColors = {
  passed: "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300",
  failed: "border-red-200 bg-red-50 text-red-800 dark:border-red-800 dark:bg-red-950/60 dark:text-red-300",
  error: "border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-300",
} as const;

function verdictClass(status: JobCaseStatus) {
  return status === "passed" || status === "failed" || status === "error" ? verdictColors[status] : "";
}

export function ModuleCaseBadge({ status, active }: { status: JobCaseStatus; active: boolean }) {
  const color = verdictClass(status) || "border-border bg-muted text-muted-foreground";
  return <span className={`inline-flex whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium ${color}`}>
    {status === "pending" && !active ? "未执行" : caseLabel[status]}
  </span>;
}

export function ModuleTestProgress({ id, evaluation, textMode }: { id: string; evaluation: ModuleEvaluation; textMode: boolean }) {
  const { total, done, counts, phase, active, status, stopping, recoveryState, currentCase, startedAt, finishedAt } = evaluation;
  const [metrics, setMetrics] = useState<JobLatency>();
  const [metricsError, setMetricsError] = useState(false);
  useEffect(() => {
    if (active || !done) return;
    const controller = new AbortController();
    fetch(`/api/module-tests?id=${encodeURIComponent(id)}&metrics=1`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("无法获取时延汇总");
        const data = await response.json();
        if (!controller.signal.aborted) { setMetrics(data ?? undefined); setMetricsError(false); }
      }).catch(() => { if (!controller.signal.aborted) setMetricsError(true); });
    return () => controller.abort();
  }, [id, done, active]);

  const activity = stopping ? "已请求停止，等待现场 Agent 确认" : recoveryState === "waiting_agent" ? "现场 Agent 暂时离线，等待恢复" :
    status === "running" ? phase || "Agent 已领取，正在准备" : undefined;
  const countRows = [["通过", counts.passed, verdictColors.passed], ["失败", counts.failed, verdictColors.failed], ["异常", counts.error, verdictColors.error],
    ["跳过 / 停止", counts.skipped + counts.cancelled], [active ? "待执行" : "未执行", counts.pending]] as const;
  const stamp = (value: string) => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });

  return <div className="space-y-4 rounded-lg border bg-muted/30 p-4">
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
      <h3 className="font-semibold">执行进度</h3><span className="tabular-nums">已处理 {done} / {total}</span>
    </div>
    {!!total && <progress className="block h-2.5 w-full accent-primary" max={total} value={done} aria-label="模块用例执行进度" />}
    {activity && <p className="text-sm text-muted-foreground" role="status">{activity}{!stopping && currentCase ? ` · ${currentCase}` : ""}</p>}
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-5">
      {countRows.map(([title, value, color]) => <div key={title} className={`rounded-md border px-3 py-2 ${color ?? "bg-card"}`}>
        <dt className="text-xs">{title}</dt><dd className="text-lg font-semibold tabular-nums">{value}</dd>
      </div>)}
    </dl>
    {(startedAt || finishedAt) && <p className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted-foreground">
      {startedAt && <span>开始 {stamp(startedAt)}</span>}{finishedAt && <span>结束 {stamp(finishedAt)}</span>}
    </p>}
    {evaluation.error && <p role="alert" className="text-sm text-red-700">{evaluation.error}</p>}
    {!active && done > 0 && !metrics && !metricsError && <p role="status" className="text-sm text-muted-foreground">正在读取时延汇总…</p>}
    {metricsError && <p role="alert" className="text-sm text-red-700">暂时无法读取时延汇总。</p>}
    {metrics && <div className="grid gap-4 md:grid-cols-2">
      {(["fast", "slow"] as const).map((path) => <div key={path} className="space-y-2 rounded-md border bg-card p-3">
        <h4 className="text-sm font-medium">实测{path === "fast" ? "快" : "慢"}路径时延</h4>
        <PathLatencyValues metrics={metrics} path={path} showWss showAsrToWss={!textMode} />
      </div>)}
    </div>}
  </div>;
}

type Evidence = Omit<NonNullable<ReturnType<typeof moduleCaseEvidence>>, "latency"> & {
  latency: ComponentProps<typeof CaseMetricsPanels>["latency"];
};

export function ModuleTestEvidence({ id, caseId, name }: { id: string; caseId: string; name: string }) {
  const [evidence, setEvidence] = useState<Evidence>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch(`/api/module-tests?id=${encodeURIComponent(id)}&case=${encodeURIComponent(caseId)}`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error ?? "无法读取用例详情");
        if (!controller.signal.aborted) setEvidence(data);
      }).catch((problem) => { if (!controller.signal.aborted) setError(problem.message); });
    return () => controller.abort();
  }, [id, caseId]);

  const back = evidence?.back;
  return <div aria-label="模块用例结果" className="space-y-3 rounded-lg border bg-muted/30 p-4 text-sm">
    <h3 className="font-semibold">{caseId} · {name}</h3>
    {error ? <p role="alert" className="text-red-700">{error}</p> : !evidence ? <p role="status">正在读取评测证据…</p> : <>
      {evidence.reason && <p>{evidence.reason}</p>}
      {evidence.actualTitle && <p>实际播放 {evidence.actualTitle}</p>}
      {(evidence.attempts?.length ?? 0) > 1 && <ol aria-label="用例执行记录" className="space-y-1 text-muted-foreground">
        {evidence.attempts?.map(({ number, status, reason, dispatched }) => <li key={number}>
          第 {number} 次尝试 · {dispatched === false ? "未下发点击" : <ModuleCaseBadge status={status} active={false} />}{reason ? ` · ${reason}` : ""}
        </li>)}
      </ol>}
      {back?.status === "returned" && <p>已确认返回模块页签</p>}
      {back?.status === "already_on_module" && <p>已确认当前仍在模块页签</p>}
      {back?.status === "unconfirmed" && <p className="text-amber-800">{back.error || "未能确认返回模块页签。"}</p>}
      {back?.attempts?.some(({ reason }) => reason) && <ul className="space-y-1 text-muted-foreground">
        {back.attempts.map(({ number, reason }) => reason && <li key={number}>第 {number} 次返回 · {reason}</li>)}
      </ul>}
      {evidence.video && <div className="max-w-3xl space-y-1">
        <p className="text-xs font-medium text-muted-foreground">设备录屏</p>
        <video controls preload="none" poster={evidence.frames[0]?.url} src={evidence.video.url}
          aria-label="模块用例设备录屏" className="max-h-[420px] w-full rounded-md bg-black object-contain" />
      </div>}
      {!!evidence.frames.length && <div className="flex flex-wrap gap-3">
        {evidence.frames.map(({ url, label }) => <ScreenshotPreview key={url} src={url} label={label} compact />)}
      </div>}
      {evidence.latency && <CaseMetricsPanels latency={evidence.latency} utteranceLogs={evidence.utteranceLogs} />}
    </>}
  </div>;
}
