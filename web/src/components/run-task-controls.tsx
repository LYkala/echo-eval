"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { JobMeta, JobPauseState } from "@/lib/jobs";

const pauseLabels: Record<JobPauseState, string> = {
  pausing: "等待暂停",
  paused: "已暂停",
  resuming: "正在继续",
};

export function RunStatusBadge({ status, pauseState }: { status: string; pauseState?: JobPauseState }) {
  if (pauseState) return <Badge variant="secondary">{pauseLabels[pauseState]}</Badge>;
  if (status === "passed") return <Badge variant="pass">PASS</Badge>;
  if (status === "failed") return <Badge variant="fail">FAIL</Badge>;
  if (status === "running" || status === "queued") {
    return <Badge variant="running">{status === "running" ? "进行中" : "排队中"}</Badge>;
  }
  return <Badge variant="secondary">{status === "cancelled" ? "已停止" : status}</Badge>;
}

export function RunTaskControls({ job, phase, disabled, onUpdate }: {
  job: Pick<JobMeta, "id" | "pauseSupported" | "pauseState">;
  phase?: string;
  disabled?: boolean;
  onUpdate?: (job: JobMeta) => void;
}) {
  const router = useRouter();
  const [pending, setPending] = useState<"pause" | "resume" | "stop" | null>(null);
  const [error, setError] = useState("");
  const wantsResume = job.pauseState === "pausing" || job.pauseState === "paused";
  const deviceDone = phase === "judging" || phase === "finished";
  const busy = !!pending || disabled;

  useEffect(() => {
    if (onUpdate) return;
    const timer = setInterval(() => router.refresh(), 1500);
    return () => clearInterval(timer);
  }, [job.id, onUpdate, router]);

  async function send(action: "pause" | "resume" | "stop") {
    setPending(action);
    setError("");
    try {
      const response = await fetch(`/api/runs/${encodeURIComponent(job.id)}`, action === "stop"
        ? { method: "DELETE" }
        : { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }) });
      const result = (await response.json()) as JobMeta;
      if (!response.ok) throw new Error(result.error || `任务操作失败（HTTP ${response.status}）`);
      if (onUpdate) onUpdate(result);
      else router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap gap-2">
        {job.pauseSupported && (wantsResume || !deviceDone) && (
          <Button type="button" variant="outline" disabled={busy || job.pauseState === "resuming"}
            onClick={() => void send(wantsResume ? "resume" : "pause")}>
            {wantsResume ? "继续测试" : "暂停测试"}
          </Button>
        )}
        <Button type="button" variant="destructive" disabled={busy} onClick={() => void send("stop")}>
          {pending === "stop" ? "正在停止…" : "停止测试"}
        </Button>
      </div>
      {job.pauseState === "pausing" && <p role="status" className="text-xs text-muted-foreground">当前用例收尾后暂停。</p>}
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  );
}
