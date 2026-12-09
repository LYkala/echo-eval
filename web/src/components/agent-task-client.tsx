"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Play, Square } from "lucide-react";
import type { AgentTaskView } from "@/lib/agent-task-types";
import { AgentTaskExecution } from "@/components/agent-task-execution";
import { CloudDeviceSelect, selectedCloudDevice, useCloudDevices } from "@/components/cloud-device-select";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

async function requestJob(url: string, options?: RequestInit): Promise<AgentTaskView | null> {
  const response = await fetch(url, { ...options, cache: "no-store" });
  const body = await response.json().catch(() => null) as { job?: AgentTaskView | null; error?: string } | null;
  if (!response.ok || !body || !("job" in body)) throw new Error(body?.error || `读取任务状态失败（${response.status}）`);
  return body.job ?? null;
}

function isActive(job: AgentTaskView | null) {
  return job?.status === "queued" || job?.status === "running";
}

export function AgentTaskClient({ cloud }: { cloud: boolean }) {
  const [task, setTask] = useState("");
  const [job, setJob] = useState<AgentTaskView | null>(null);
  const [loading, setLoading] = useState(true);
  const [operation, setOperation] = useState<"start" | "stop" | null>(null);
  const [actionError, setActionError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [pickedId, setPickedId] = useState("");
  const { devices, loadError } = useCloudDevices(cloud);
  const supportedDevices = (devices ?? []).filter(({ enabled, online, deviceOk, agentTask }) =>
    enabled && online && deviceOk && agentTask,
  );
  const active = isActive(job);
  const activeId = active ? job?.id : undefined;
  const runningAgentId = active ? job?.agentId : undefined;
  const selectedDevice = selectedCloudDevice(supportedDevices, runningAgentId ?? pickedId);
  const deviceHelp = loadError ? "暂时无法读取现场设备，正在重连。"
    : !devices ? "正在读取现场设备…"
    : !supportedDevices.length ? "暂无可用设备。请启动支持任务式评测的现场 Agent 并连接 S50。"
    : undefined;

  useEffect(() => {
    const controller = new AbortController();
    requestJob("/api/agent-tasks", { signal: controller.signal }).then((current) => {
      if (controller.signal.aborted) return;
      setJob(current);
      if (current) setTask((value) => value || current.task);
    }).catch((err: Error) => {
      if (!controller.signal.aborted) setConnectionError(err.message);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!activeId || operation) return;
    const controller = new AbortController();
    const url = `/api/agent-tasks?id=${encodeURIComponent(activeId)}`;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function poll() {
      try {
        const current = await requestJob(url, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob((previous) => previous?.id === activeId && isActive(previous) ? current : previous);
        setConnectionError("");
        if (!isActive(current)) return;
      } catch {
        if (!controller.signal.aborted) setConnectionError("暂时无法更新执行记录，正在重连。");
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 1000);
    }

    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [activeId, operation]);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!task.trim() || loading || operation || active || (cloud && !selectedDevice)) return;
    setOperation("start");
    setActionError("");
    try {
      const current = await requestJob("/api/agent-tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task: task.trim(), agentId: cloud ? selectedDevice?.agentId : undefined }),
      });
      if (!current) throw new Error("启动后未收到任务记录");
      setJob(current);
      setConnectionError("");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setOperation(null);
    }
  }

  async function stop() {
    if (!activeId || operation || job?.stopRequested) return;
    setOperation("stop");
    setActionError("");
    try {
      setJob(await requestJob(`/api/agent-tasks?id=${encodeURIComponent(activeId)}`, { method: "DELETE" }));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setOperation(null);
    }
  }

  return (
    <div className="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(17rem,0.8fr)_minmax(0,1.65fr)]">
      <Card className="min-w-0">
        <CardHeader>
          <CardTitle>输入任务</CardTitle>
          <CardDescription>同一步连续四次截图验证未达成时，任务会自动中断。</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={start}>
            {cloud && <CloudDeviceSelect id="agent-task-device" label="现场设备" devices={supportedDevices}
              value={selectedDevice?.agentId ?? ""} disabled={active || operation !== null || !supportedDevices.length}
              help={deviceHelp} onChange={setPickedId} />}
            <div className="space-y-2">
              <Label htmlFor="agent-task-goal">任务目标</Label>
              <textarea id="agent-task-goal" rows={4} required maxLength={1000} value={task} onChange={(event) => setTask(event.target.value)}
                disabled={active || operation !== null}
                placeholder="例如，在芒果TV打开后会友期并调到二倍速"
                className="block w-full resize-y rounded-md border border-input bg-background px-3 py-2 text-sm leading-relaxed placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-70" />
            </div>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={loading || active || operation !== null || !task.trim() || (cloud && !selectedDevice)}>
                <Play className="size-4" aria-hidden="true" />{operation === "start" ? "正在启动…" : "开始执行"}
              </Button>
              {active && <Button type="button" variant="outline" disabled={operation !== null || job?.stopRequested} onClick={() => void stop()}>
                <Square className="size-4" aria-hidden="true" />{operation === "stop" || job?.stopRequested ? "正在停止…" : "停止任务"}
              </Button>}
            </div>
            {actionError && <p role="alert" className="[overflow-wrap:anywhere] text-sm text-destructive">{actionError}</p>}
          </form>
        </CardContent>
      </Card>

      <AgentTaskExecution job={job} loading={loading} connectionError={connectionError} />
    </div>
  );
}
