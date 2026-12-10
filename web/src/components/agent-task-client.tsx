"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Play, Square } from "lucide-react";
import type { AgentTaskSelection, AgentTaskView } from "@/lib/agent-task-types";
import { AgentTaskExecution } from "@/components/agent-task-execution";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

const selectClassName = "block h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-70";

async function requestJob(url: string, options?: RequestInit): Promise<AgentTaskView | null> {
  const response = await fetch(url, { ...options, cache: "no-store" });
  const body = await response.json().catch(() => null) as { job?: AgentTaskView | null; error?: string } | null;
  if (!response.ok || !body || !("job" in body)) throw new Error(body?.error || `读取任务状态失败（${response.status}）`);
  return body.job ?? null;
}

export function AgentTaskClient({ apps }: { apps: string[] }) {
  const [scope, setScope] = useState<AgentTaskSelection["scope"]>("home");
  const [app, setApp] = useState("");
  const [job, setJob] = useState<AgentTaskView | null>(null);
  const [loading, setLoading] = useState(true);
  const [operation, setOperation] = useState<"start" | "stop" | null>(null);
  const [actionError, setActionError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const running = job?.status === "running";
  const runningId = running ? job.id : null;
  const canStart = !loading && !operation && !running && (scope !== "app" || apps.includes(app));

  useEffect(() => {
    const controller = new AbortController();
    requestJob("/api/agent-tasks", { signal: controller.signal }).then((current) => {
      if (controller.signal.aborted) return;
      setJob(current);
      if (current?.selection) {
        setScope(current.selection.scope);
        if (current.selection.scope === "app") {
          const selected = current.selection.app;
          setApp(apps.includes(selected) ? selected : "");
        }
      }
    }).catch((err: Error) => {
      if (!controller.signal.aborted) setConnectionError(err.message);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [apps]);

  useEffect(() => {
    if (!runningId || operation) return;
    const controller = new AbortController();
    const url = `/api/agent-tasks?id=${encodeURIComponent(runningId)}`;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function poll() {
      try {
        const current = await requestJob(url, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob((previous) => previous?.id === runningId && previous.status === "running" ? current : previous);
        setConnectionError("");
        if (current?.status !== "running") return;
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
  }, [runningId, operation]);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canStart) return;
    setOperation("start");
    setActionError("");
    try {
      const current = await requestJob("/api/agent-tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scope === "app" ? { scope, app } : { scope }),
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
    if (!runningId || operation) return;
    setOperation("stop");
    setActionError("");
    try {
      setJob(await requestJob(`/api/agent-tasks?id=${encodeURIComponent(runningId)}`, { method: "DELETE" }));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setOperation(null);
    }
  }

  return (
    <div className="grid min-h-0 min-w-0 flex-1 grid-rows-[fit-content(43%)_minmax(0,1fr)] gap-4 md:grid-cols-[minmax(15rem,0.8fr)_minmax(0,1.65fr)] md:grid-rows-[minmax(0,1fr)] md:gap-5">
      <Card className="min-h-0 overflow-y-auto overscroll-y-contain md:max-h-full md:self-start">
        <CardHeader className="p-4 sm:p-5">
          <CardTitle>评测范围</CardTitle>
          <CardDescription>探索使用 S50 文字接口，与批量测试和预置校准分时运行。</CardDescription>
        </CardHeader>
        <CardContent className="px-4 pb-4 sm:px-5 sm:pb-5">
          <form className="space-y-3 md:space-y-4" onSubmit={start}>
            <fieldset disabled={loading || running || operation !== null} className="grid grid-cols-2 gap-3 md:grid-cols-1">
              <div className={scope === "app" ? "min-w-0 space-y-1.5" : "col-span-full space-y-1.5"}>
                <Label htmlFor="agent-task-scope">评测对象</Label>
                <select id="agent-task-scope" className={selectClassName} value={scope} onChange={(event) => setScope(event.target.value as AgentTaskSelection["scope"])}>
                  <option value="home">S50 首页</option>
                  <option value="settings">S50 设置</option>
                  <option value="app" disabled={!apps.length}>指定 App</option>
                </select>
              </div>
              {scope === "app" && (
                <div className="min-w-0 space-y-1.5">
                  <Label htmlFor="agent-task-app">应用</Label>
                  <select id="agent-task-app" className={selectClassName} value={app} onChange={(event) => setApp(event.target.value)} required>
                    <option value="" disabled>请选择 App</option>
                    {apps.map((name) => <option key={name} value={name}>{name}</option>)}
                  </select>
                </div>
              )}
            </fieldset>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={!canStart}>
                <Play className="size-4" aria-hidden="true" />{operation === "start" ? "正在启动…" : "开始执行"}
              </Button>
              {running && <Button type="button" variant="outline" disabled={operation !== null} onClick={() => void stop()}>
                <Square className="size-4" aria-hidden="true" />{operation === "stop" ? "正在停止…" : "停止任务"}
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
