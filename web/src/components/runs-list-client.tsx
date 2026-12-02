"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { formatExecutionTime } from "@/components/case-execution-details";
import { Button } from "@/components/ui/button";
import { RunStatusBadge } from "@/components/run-task-controls";
import type { JobPauseState } from "@/lib/jobs";

export type RunsListJob = {
  id: string;
  datasetName: string;
  backend: string;
  status: string;
  completed?: boolean;
  startedAt?: string;
  finishedAt?: string;
  pauseState?: JobPauseState;
  demo?: boolean;
  passed?: number;
  failed?: number;
  errors?: number;
  mediaPurged?: boolean;
  mediaBytesFreed?: number;
};

function formatElapsedTime(startedAt?: string, finishedAt?: string) {
  if (!startedAt || !finishedAt) return null;
  const seconds = Math.floor((Date.parse(finishedAt) - Date.parse(startedAt)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return [hours ? `${hours} 小时` : "", minutes ? `${minutes} 分` : "", `${seconds % 60} 秒`]
    .filter(Boolean)
    .join(" ");
}

export function RunsListClient({ initialJobs }: { initialJobs: RunsListJob[] }) {
  const [jobs, setJobs] = useState(initialJobs);
  const [busyJob, setBusyJob] = useState<{ id: string; action: "purge" | "delete" } | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const operationsBusy = batchBusy || busyJob !== null;

  const refresh = useCallback(async () => {
    const res = await fetch("/api/runs", { cache: "no-store" });
    const data = (await res.json()) as { items?: RunsListJob[] };
    setJobs(data.items || []);
  }, []);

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
      await refresh();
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
      await refresh();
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
      setJobs((current) => current.filter((job) => job.id !== jobId));
      setMsg(data.warning ? `已删除任务 ${jobId}。${data.warning}` : `已删除任务 ${jobId}`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyJob(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          disabled={operationsBusy}
          onClick={() => void purgeAll()}
        >
          {batchBusy ? "清理中…" : "清理全部历史媒体"}
        </Button>
        <p className="text-xs text-muted-foreground">
          默认瘦身：删除 mp4 / 截帧 / wav，保留任务与评判结果；不触及 precondition_cache。
        </p>
      </div>
      {msg ? <p role="status" className="text-sm text-muted-foreground">{msg}</p> : null}
      <ul className="space-y-3">
        {jobs.map((j) => {
          const active = j.status === "running" || j.status === "queued";
          const deletable = !j.demo && ["passed", "failed", "error", "cancelled"].includes(j.status);
          const elapsedTime = formatElapsedTime(j.startedAt, j.finishedAt);
          return (
            <li
              key={j.id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border/80 bg-card px-4 py-3"
            >
              <Link href={`/runs/${j.id}`} className="min-w-0 flex-1 basis-full hover:opacity-90 sm:basis-0">
                <div className="font-medium">{j.id}</div>
                <div className="text-sm text-muted-foreground">
                  {j.datasetName} · {j.backend}
                  {j.demo ? " · 演示" : ""}
                  {j.mediaPurged ? " · 媒体已清理" : ""}
                </div>
                <dl className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums" aria-label="任务执行时间（北京时间）">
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
                </dl>
              </Link>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">
                  P{j.passed ?? 0}/F{j.failed ?? 0}/E{j.errors ?? 0}
                </span>
                <RunStatusBadge status={j.status} completed={j.completed} pauseState={j.pauseState} />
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
            </li>
          );
        })}
      </ul>
    </div>
  );
}
