"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowUpRight, Eraser } from "lucide-react";
import { useEffect, useState, useTransition } from "react";
import { formatExecutionTime } from "@/components/case-execution-details";
import { EvaluationLabelFilter } from "@/components/evaluation-label-filter";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { RunStatusBadge } from "@/components/run-task-controls";
import { parseBeijingTimestamp } from "@/lib/beijing-time";
import { evaluationLabels, isEvaluationLabel } from "@/lib/evaluation-label";
import type { JobLatency } from "@/lib/job-path-latency";
import { PathLatencyValues } from "@/components/path-latency-values";
import type { JobPathSuccess } from "@/lib/job-path-success";
import { utteranceSuccessRule } from "@/lib/job-case-status";
import type { JobSummary, JobSummaryPage } from "@/lib/jobs";
import { runListHref, runPageSizes } from "@/lib/run-list-query";

const pathMetrics = [
  { key: "fast", label: "快路径", dot: "bg-emerald-500" },
  { key: "slow", label: "慢路径", dot: "bg-orange-500" },
] as const;

const successRateFormat = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const successRateMethod = "通过用例数 ÷（通过 + 失败 + 错误用例数）";
const utteranceSuccessMethod = `已获得逐句评判或已记录执行错误的语料中，通过语料的比例。人工标注优先。${utteranceSuccessRule}`;
const matchedAsrSuccessMethod = "在纳入语料成功率统计且判为转写相同的语料中，执行通过的比例。";
const pathSuccessMethod = `按语料分类统计。${utteranceSuccessMethod}`;
type PathLatencyState = { status: "loading" | "error" } | { status: "ready"; items: Record<string, JobLatency> };
type PathSuccessState = { status: "loading" | "error" } | { status: "ready"; items: Record<string, JobPathSuccess>; incomplete?: boolean };
type MediaBytesState = { status: "loading" | "error" } | { status: "ready"; items: Record<string, number | null> };

function formatMediaGb(bytes: number) {
  if (bytes > 0 && bytes < 1_000_000) return "<0.001 GB";
  return `${(bytes / 1_000_000_000).toFixed(3)} GB`;
}

function formatElapsedTime(startedAt?: string, finishedAt?: string) {
  if (!startedAt || !finishedAt) return null;
  const seconds = Math.floor((parseBeijingTimestamp(finishedAt) - parseBeijingTimestamp(startedAt)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return [hours ? `${hours} 小时` : "", minutes ? `${minutes} 分` : "", `${seconds % 60} 秒`]
    .filter(Boolean)
    .join(" ");
}

export function RunsListClient({ listing }: { listing: JobSummaryPage }) {
  const {items: jobs, label, page, pageSize, total} = listing;
  const router = useRouter();
  const [navigating, startTransition] = useTransition();
  const [busyJob, setBusyJob] = useState<{ id: string; action: "purge" | "delete" } | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [pathLatency, setPathLatency] = useState<PathLatencyState>({ status: "loading" });
  const [latencyRefresh, setLatencyRefresh] = useState(0);
  const [pathSuccess, setPathSuccess] = useState<PathSuccessState>({ status: "loading" });
  const [successRefresh, setSuccessRefresh] = useState(0);
  const [mediaBytes, setMediaBytes] = useState<MediaBytesState>({ status: "loading" });
  const [mediaRefresh, setMediaRefresh] = useState(0);
  const operationsBusy = batchBusy || busyJob !== null || navigating;
  const jobIds = jobs.map(job => job.id).join(",");
  const pathJobIds = jobs.filter(job => !job.isDialogue).map(job => job.id).join(",");
  const emptySuccess = pathSuccess.status === "loading" ? "…" : pathSuccess.status === "error" ? "待重试" : "—";

  function refresh() {
    startTransition(() => router.refresh());
    setLatencyRefresh((revision) => revision + 1);
    setSuccessRefresh((revision) => revision + 1);
    setMediaRefresh((revision) => revision + 1);
  }

  useEffect(() => {
    if (!pathJobIds) return;
    const controller = new AbortController();
    setPathLatency({ status: "loading" });
    async function load() {
      try {
        const response = await fetch(`/api/runs?view=path-latency&ids=${encodeURIComponent(pathJobIds)}`, { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = (await response.json()) as { items: Record<string, JobLatency> };
        if (!controller.signal.aborted) setPathLatency({ status: "ready", items: data.items });
      } catch {
        if (!controller.signal.aborted) setPathLatency({ status: "error" });
      }
    }
    void load();
    return () => controller.abort();
  }, [pathJobIds, latencyRefresh]);

  useEffect(() => {
    if (!pathJobIds) return;
    const controller = new AbortController();
    setPathSuccess({ status: "loading" });
    async function load() {
      try {
        const response = await fetch(`/api/runs?view=utterance-success&ids=${encodeURIComponent(pathJobIds)}`, { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = (await response.json()) as { items?: Record<string, JobPathSuccess>; error?: string } | null;
        if (!data?.items || Array.isArray(data.items) || Object.values(data.items).some((item) => !item?.overall)) {
          throw new Error("语料成功率接口缺少整体统计");
        }
        if (!controller.signal.aborted) setPathSuccess({ status: "ready", items: data.items, incomplete: Boolean(data.error) });
      } catch {
        if (!controller.signal.aborted) setPathSuccess({ status: "error" });
      }
    }
    void load();
    return () => controller.abort();
  }, [pathJobIds, successRefresh]);

  useEffect(() => {
    if (!jobIds) return;
    const controller = new AbortController();
    setMediaBytes({ status: "loading" });
    async function load() {
      try {
        const response = await fetch(`/api/runs?view=media-bytes&ids=${encodeURIComponent(jobIds)}`, { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = (await response.json()) as { items: Record<string, number | null> };
        if (!controller.signal.aborted) setMediaBytes({ status: "ready", items: data.items });
      } catch {
        if (!controller.signal.aborted) setMediaBytes({ status: "error" });
      }
    }
    void load();
    return () => controller.abort();
  }, [jobIds, mediaRefresh]);

  async function purgeOne(jobId: string) {
    if (operationsBusy) return;
    if (
      !window.confirm(
        `清理任务「${jobId}」的录屏/截帧/步骤音频？\n保留评判结果与任务记录。进行中的任务不可清理。`
      )
    ) {
      return;
    }
    setBusyJob({ id: jobId, action: "purge" });
    setMsg("");
    try {
      const res = await fetch("/api/runs/cleanup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "purge_media", jobId }),
      });
      const data = (await res.json()) as {
        error?: string;
        reason?: string;
        bytesFreedLabel?: string;
        skipped?: boolean;
      };
      if (!res.ok) throw new Error(data.error || data.reason || `HTTP ${res.status}`);
      setMsg(
        data.skipped
          ? data.reason || "已跳过"
          : `已清理 ${jobId}，释放约 ${data.bytesFreedLabel || "0 B"}`
      );
      refresh();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusyJob(null);
    }
  }

  async function purgeAll() {
    if (operationsBusy) return;
    if (
      !window.confirm(
        "清理全部已结束任务的录屏/截帧/步骤音频？\n保留任务列表与评判摘要；不删除预置缓存。运行中任务会跳过。"
      )
    ) {
      return;
    }
    setBatchBusy(true);
    setMsg("");
    try {
      const res = await fetch("/api/runs/cleanup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "purge_media" }),
      });
      const data = (await res.json()) as {
        error?: string;
        bytesFreedLabel?: string;
        purged?: number;
        skipped?: number;
      };
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      setMsg(
        `批量瘦身完成：清理 ${data.purged ?? 0} 个，跳过 ${data.skipped ?? 0} 个，释放约 ${
          data.bytesFreedLabel || "0 B"
        }`
      );
      refresh();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBatchBusy(false);
    }
  }

  async function deleteOne(jobId: string) {
    if (operationsBusy) return;
    if (!window.confirm(`删除任务「${jobId}」？\n将删除任务记录和仅属于该任务的产物。删除后无法恢复。`)) return;

    setBusyJob({ id: jobId, action: "delete" });
    setMsg("");
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(jobId)}/history`, { method: "DELETE" });
      const data: { deleted?: boolean; error?: string; warning?: string } = await res.json().catch(() => ({}));
      if (!res.ok || data?.deleted !== true) throw new Error(data?.error || `删除任务失败（HTTP ${res.status}）`);
      setMsg(data.warning ? `已删除任务 ${jobId}。${data.warning}` : `已删除任务 ${jobId}`);
      if (jobs.length === 1 && page > 1) {
        startTransition(() => router.replace(runListHref({label, page: page - 1, pageSize}), {scroll: false}));
      } else {
        startTransition(() => router.refresh());
      }
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyJob(null);
    }
  }

  return (
    <Card id="run-records" className="scroll-mt-4" aria-busy={navigating}>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-4 sm:px-6">
        <div>
          <h2 className="text-base font-semibold">任务记录 <span className="ml-1 text-sm font-medium text-muted-foreground">{total}</span></h2>
          <p className="mt-1 text-xs text-muted-foreground">清理媒体可释放磁盘空间，保留任务与评判结果。</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <EvaluationLabelFilter value={label} onChange={(next) => {
            const nextLabel = isEvaluationLabel(next) ? next : "all";
            if (label !== nextLabel) {
              startTransition(() => router.push(runListHref({label: nextLabel, page: 1, pageSize}), {scroll: false}));
            }
          }} />
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={operationsBusy}
            onClick={() => void purgeAll()}
          >
            <Eraser className="size-4" aria-hidden="true" />
            {batchBusy ? "清理中…" : "清理全部历史媒体"}
          </Button>
        </div>
      </div>
      {msg ? <p role="status" className="border-b bg-accent/50 px-4 py-3 text-sm text-muted-foreground [overflow-wrap:anywhere] sm:px-6">{msg}</p> : null}
      {pathJobIds && pathLatency.status === "error" ? (
        <div role="status" className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2.5 text-sm text-muted-foreground sm:px-6">
          路径时延加载失败。
          <Button type="button" size="sm" variant="outline" onClick={() => setLatencyRefresh((revision) => revision + 1)}>重试</Button>
        </div>
      ) : null}
      {pathJobIds && (pathSuccess.status === "error" || (pathSuccess.status === "ready" && pathSuccess.incomplete)) ? (
        <div role="status" className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2.5 text-sm text-muted-foreground sm:px-6">
          {pathSuccess.status === "error" ? "语料成功率加载失败。" : "部分任务的语料成功率尚未加载。"}
          <Button type="button" size="sm" variant="outline" onClick={() => setSuccessRefresh((revision) => revision + 1)}>重试</Button>
        </div>
      ) : null}
      {jobIds && mediaBytes.status === "error" ? (
        <div role="status" className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2.5 text-sm text-muted-foreground sm:px-6">
          媒体占用加载失败。
          <Button type="button" size="sm" variant="outline" onClick={() => setMediaRefresh((revision) => revision + 1)}>重试</Button>
        </div>
      ) : null}
      {jobs.length === 0 ? (
        <p className="px-6 py-10 text-center text-sm text-muted-foreground">
          {label === "all" ? "暂无任务记录" : "暂无符合筛选条件的任务"}
        </p>
      ) : null}
      <ul className="divide-y" data-dialogue-view={label === "dialogue-voice" || undefined}>
        {jobs.map((j) => {
          const active = j.status === "scheduled" || j.status === "running" || j.status === "queued";
          const deletable = !j.demo && ["passed", "failed", "error", "cancelled"].includes(j.status);
          const elapsedTime = formatElapsedTime(j.startedAt, j.finishedAt);
          const jobLatency = pathLatency.status === "ready" ? pathLatency.items[j.id] : undefined;
          const jobSuccess = pathSuccess.status === "ready" ? pathSuccess.items[j.id] : undefined;
          const overallSuccess = jobSuccess?.overall;
          const matchedAsrSuccess = jobSuccess?.asr_match?.overall;
          const jobMediaBytes = mediaBytes.status === "ready" ? mediaBytes.items[j.id] : undefined;
          return (
            <li
              key={j.id}
              className="grid min-w-0 gap-x-6 gap-y-3 px-4 py-4 transition-colors hover:bg-muted/40 sm:px-6 xl:grid-cols-[minmax(0,1fr)_auto] xl:items-center"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <Link href={`/runs/${j.id}`} prefetch={false} className="inline-flex min-w-0 items-center gap-1.5 text-sm font-semibold hover:text-primary">
                    <span className="min-w-0 [overflow-wrap:anywhere]">{j.datasetName}</span>
                    <ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  </Link>
                  <Badge variant="secondary">{evaluationLabels[j.evaluationLabel]}</Badge>
                  {j.sequence && <Badge variant="outline">连续测试 {j.sequence.index + 1}/{j.sequence.steps.length}</Badge>}
                  {j.sequence?.waiting ? <Badge variant="secondary">等待上一语种</Badge> : <RunStatusBadge status={j.status} completed={j.completed} pauseState={j.pauseState} recoveryState={j.recoveryState} />}
                  {j.totalConcurrency != null && (
                    <Badge variant="outline" className="gap-1.5 tabular-nums" title="开测时配置的总并发数，包含 1 台 S50">
                      总并发 {j.totalConcurrency}
                      {j.totalConcurrency > 1 && (
                        <span className="font-normal text-muted-foreground">· 1 台 S50 + {j.totalConcurrency - 1} 路背景流</span>
                      )}
                    </Badge>
                  )}
                </div>
                <p className="mt-1 text-xs text-muted-foreground [overflow-wrap:anywhere]">
                  <span className="font-mono">{j.id}</span> · {j.backend}{j.demo ? " · 演示" : ""}{j.mediaPurged ? " · 媒体已清理" : ""}
                </p>
                <dl className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums" aria-label="任务执行时间（北京时间）和媒体占用">
                  {j.scheduledAt && <div className="flex items-baseline gap-1">
                    <dt className="text-muted-foreground">预约（北京）</dt>
                    <dd>{formatExecutionTime(j.scheduledAt)}</dd>
                  </div>}
                  <div className="flex items-baseline gap-1">
                    <dt className="text-muted-foreground">开始</dt>
                    <dd>{formatExecutionTime(j.startedAt)}</dd>
                  </div>
                  <div className="flex items-baseline gap-1">
                    <dt className="text-muted-foreground">结束</dt>
                    <dd>{formatExecutionTime(j.finishedAt)}</dd>
                  </div>
                  {elapsedTime ? (
                    <div className="flex items-baseline gap-1">
                      <dt className="text-muted-foreground">耗时</dt>
                      <dd>{elapsedTime}</dd>
                    </div>
                  ) : null}
                  <div className="flex items-baseline gap-1" title="当前留存的媒体大小，1 GB = 1,000,000,000 字节">
                    <dt className="text-muted-foreground">媒体占用</dt>
                    <dd className="font-semibold">
                      {jobMediaBytes != null ? formatMediaGb(jobMediaBytes) : mediaBytes.status === "loading" ? "…" : "—"}
                    </dd>
                  </div>
                </dl>
              </div>
              <div className="flex min-w-0 flex-wrap items-center gap-3 xl:justify-end">
                {!j.isDialogue && <div className="inline-flex flex-wrap gap-2.5 rounded-lg border bg-muted/50 px-3 py-2 text-xs tabular-nums">
                  <span className="text-emerald-700">通过 <strong>{j.passed ?? 0}</strong></span>
                  <span className="text-rose-700">失败 <strong>{j.failed ?? 0}</strong></span>
                  <span className="text-amber-800">错误 <strong>{j.errors ?? 0}</strong></span>
                </div>}
                <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={active || !!j.mediaPurged || operationsBusy}
                  title={
                    active
                      ? "进行中不可清理"
                      : j.mediaPurged
                        ? "已清理"
                        : "删除录屏等大文件"
                  }
                  onClick={() => void purgeOne(j.id)}
                >
                  {busyJob?.id === j.id && busyJob.action === "purge" ? "清理中…" : j.mediaPurged ? "已瘦身" : "清理媒体"}
                </Button>
                {deletable ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="border-destructive/30 text-destructive hover:bg-destructive/10 hover:text-destructive"
                    disabled={operationsBusy}
                    onClick={() => void deleteOne(j.id)}
                  >
                    {busyJob?.id === j.id && busyJob.action === "delete" ? "删除中…" : "删除任务"}
                  </Button>
                ) : null}
                </div>
              </div>
              {j.isDialogue ? <DialogueSummary job={j}/> : <div
                role="group"
                aria-label="整体用例成功率、整体语料成功率、路径成功率和时延统计"
                className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border/70 text-sm tabular-nums xl:col-span-2 xl:grid-cols-[1fr_1fr_2fr_2fr]"
              >
                <dl className="min-w-0 bg-accent/60 px-3 py-2.5" title={successRateMethod}>
                  <dt className="text-xs font-medium text-muted-foreground">整体用例成功率 <span className="sr-only">{successRateMethod}</span></dt>
                  <dd className="mt-1 flex flex-wrap items-baseline gap-x-2 font-semibold text-primary">
                    {j.successRate === null ? "—" : successRateFormat.format(j.successRate)}
                    {j.scoredCount > 0 ? <span className="text-[11px] font-normal text-muted-foreground">{j.passed ?? 0}/{j.scoredCount} 条</span> : null}
                  </dd>
                </dl>
                <dl className="min-w-0 bg-accent/60 px-3 py-2.5" title={utteranceSuccessMethod}>
                  <dt className="text-xs font-medium text-muted-foreground">整体语料成功率 <span className="sr-only">{utteranceSuccessMethod}</span></dt>
                  <dd className="mt-1 flex flex-wrap items-baseline gap-x-2 font-semibold text-primary">
                    {overallSuccess?.count ? successRateFormat.format(overallSuccess.passed / overallSuccess.count) : emptySuccess}
                    {overallSuccess?.count ? <span className="text-[11px] font-normal text-muted-foreground">{overallSuccess.passed}/{overallSuccess.count} 句</span> : null}
                  </dd>
                  {!j.usesTextInterface && (
                    <>
                      <dt className="mt-2 border-t pt-2 text-xs font-medium text-muted-foreground" title={matchedAsrSuccessMethod}>
                        转写相同时的成功率
                      </dt>
                      <dd className="mt-1 flex flex-wrap items-baseline gap-x-2 font-semibold">
                        {matchedAsrSuccess?.count ? successRateFormat.format(matchedAsrSuccess.passed / matchedAsrSuccess.count) : emptySuccess}
                        {matchedAsrSuccess?.count ? (
                          <span className="text-[11px] font-normal text-muted-foreground">{matchedAsrSuccess.passed}/{matchedAsrSuccess.count} 句</span>
                        ) : null}
                      </dd>
                    </>
                  )}
                </dl>
                {pathMetrics.map(({ key, label, dot }) => {
                  const success = jobSuccess?.[key];
                  return (
                    <div key={key} className="col-span-2 min-w-0 bg-card px-3 py-2.5 sm:col-span-1">
                      <h3 className="flex items-center gap-1.5 text-xs font-medium">
                        <span className={`size-1.5 shrink-0 rounded-full ${dot}`} aria-hidden="true" />{label}
                      </h3>
                      <dl className="mt-1">
                        <div className="flex flex-wrap items-baseline justify-between gap-x-2" title={pathSuccessMethod}>
                          <dt className="text-xs text-muted-foreground">成功率 <span className="sr-only">{pathSuccessMethod}</span></dt>
                          <dd className="flex flex-wrap items-baseline gap-x-1.5 font-semibold">
                            {success?.count ? successRateFormat.format(success.passed / success.count) : emptySuccess}
                            {success?.count ? <span className="text-[11px] font-normal text-muted-foreground">{success.passed}/{success.count} 句</span> : null}
                          </dd>
                        </div>
                      </dl>
                      <div className="mt-2 border-t pt-2" aria-label={`实测${label}时延`}>
                        <PathLatencyValues metrics={jobLatency} path={key} loading={pathLatency.status === "loading"} />
                      </div>
                    </div>
                  );
                })}
              </div>}
            </li>
          );
        })}
      </ul>
      {total > 0 && <RunsPagination listing={listing} />}
    </Card>
  );
}

function RunsPagination({ listing }: { listing: JobSummaryPage }) {
  const {items, label, page, pageSize, total, totalPages} = listing;
  const offset = (page - 1) * pageSize;
  const pageHref = (number: number, size = pageSize) => `${runListHref({label, page: number, pageSize: size})}#run-records`;
  const numberedPages = [...new Set([1, page - 1, page, page + 1, totalPages])]
    .filter(number => number >= 1 && number <= totalPages)
    .sort((a, b) => a - b);
  const pageButton = buttonVariants({size: "sm", variant: "outline"});
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t px-4 py-3 sm:px-6">
      <p className="text-sm tabular-nums text-muted-foreground">第 {offset + 1}–{offset + items.length} 条，共 {total} 条</p>
      <div className="ml-auto flex flex-wrap items-center justify-end gap-x-4 gap-y-2">
        {totalPages > 1 && (
          <nav className="flex flex-wrap items-center justify-end gap-1.5" aria-label="任务分页">
            {page > 1
              ? <Link href={pageHref(page - 1)} prefetch={false} className={pageButton}>上一页</Link>
              : <Button type="button" variant="outline" size="sm" disabled>上一页</Button>}
            {numberedPages.map((number, index) => (
              <span key={number} className="flex items-center gap-1.5">
                {index > 0 && number - numberedPages[index - 1] > 1 && <span aria-hidden="true">…</span>}
                {number === page
                  ? <span className={buttonVariants({size: "sm"})} aria-current="page" aria-label={`第 ${number} 页`}>{number}</span>
                  : <Link href={pageHref(number)} prefetch={false} className={pageButton} aria-label={`第 ${number} 页`}>{number}</Link>}
              </span>
            ))}
            {page < totalPages
              ? <Link href={pageHref(page + 1)} prefetch={false} className={pageButton}>下一页</Link>
              : <Button type="button" variant="outline" size="sm" disabled>下一页</Button>}
          </nav>
        )}
        <nav className="flex items-center justify-end gap-1" aria-label="任务每页条数">
          <span className="text-sm text-muted-foreground">每页</span>
          {runPageSizes.map((size) => size === pageSize
            ? <span key={size} className={buttonVariants({size: "sm", variant: "secondary"})}
                aria-current="true" aria-label={`每页 ${size} 条`}>{size}</span>
            : <Link key={size} href={pageHref(1, size)} prefetch={false}
                className={buttonVariants({size: "sm", variant: "ghost"})} aria-label={`每页 ${size} 条`}>{size}</Link>)}
        </nav>
      </div>
    </div>
  );
}

function DialogueSummary({job}:{job:JobSummary}) {
  if (job.status === "scheduled") return <p className="text-xs text-muted-foreground xl:col-span-2">等待预约时间，可进入任务详情取消预约。</p>;
  const data=job.dialogue;
  const percent=(n:number)=>(100*n).toFixed(2)+"%";
  if (!data) return <p className="text-xs text-muted-foreground xl:col-span-2">
    {job.status==="running"||job.status==="queued"?"等待主对话评分":"暂无按轮汇总的问答指标，进入任务查看原始报告。"}
  </p>;
  const v = data.verdicts;
  return <dl aria-label="主对话指标" className={"grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border/70 text-sm tabular-nums xl:col-span-2 " + (v ? "sm:grid-cols-3" : "sm:grid-cols-4")}>
    {[
      ...(v ? [
        ["执行完成率",percent(v.completed / v.total),v.completed+"/"+v.total+" 轮"],
        ["设备交互成功率",v.ordinary ? percent(v.success / v.ordinary) : "—",v.success+"/"+v.ordinary+" 轮 · 待确认 "+v.unconfirmed],
      ] : []),
      ["问答成功率",percent(data.success / data.planned),data.success+"/"+data.planned+" 轮"],
      ["ASR 准确率 · 全量",data.asr==null?"—":percent(data.asr)],
      ["端到端首音时延 (ms)","设备首播 "+(data.firstOutput?.toFixed(1) ?? "—"),"录音首音 "+(data.firstAudio?.toFixed(1) ?? "—")],
      ["完整播放",data.played+" / "+(v?.total ?? data.planned)+" 轮"],
    ].map(([name,value,hint],i)=><div key={name} className={"min-w-0 px-3 py-2.5 "+(i?"bg-card":"bg-accent/60")}>
      <dt className="text-xs font-medium text-muted-foreground">{name}</dt>
      <dd className={"mt-1 flex flex-wrap items-baseline gap-x-2 font-semibold "+(i?"":"text-primary")}>{value}
        {hint && <span className="text-[11px] font-normal text-muted-foreground">{hint}</span>}
      </dd>
    </div>)}
  </dl>;
}
