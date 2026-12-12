"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { ChevronRight, Play, Square } from "lucide-react";
import {
  AGENT_GOAL_MAX_LENGTH, AGENT_RECENT_HISTORY_LIMIT, type AgentTaskSelection, type AgentTaskSummary, type AgentTaskView,
} from "@/lib/agent-task-types";
import { formatBeijingTime } from "@/lib/beijing-time";
import { AgentTaskExecution } from "@/components/agent-task-execution";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

const selectClassName = "block h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-70";
type RecentTask = Pick<AgentTaskSummary, "id" | "task" | "startedAt" | "goal">;

async function requestJob(url: string, options?: RequestInit): Promise<AgentTaskView | null> {
  const response = await fetch(url, { ...options, cache: "no-store" });
  const body = await response.json().catch(() => null) as { job?: AgentTaskView | null; error?: string } | null;
  if (!response.ok || !body || !("job" in body)) throw new Error(body?.error || `读取任务状态失败（${response.status}）`);
  return body.job ?? null;
}

function RecentAgentHistory({ tasks }: { tasks: RecentTask[] }) {
  return (
    <Card className="flex min-h-0 flex-col overflow-hidden md:flex-1">
      <CardHeader className="flex shrink-0 flex-row items-center justify-between space-y-0 border-b px-4 py-3 sm:px-5">
        <CardTitle>历史任务</CardTitle>
        <Button asChild variant="ghost" size="sm" className="h-7 px-2 text-xs">
          <Link href="/agent-task/history">查看全部</Link>
        </Button>
      </CardHeader>
      {tasks.length ? (
        <ul aria-label="近期探索任务" className="min-h-0 flex-1 divide-y overflow-y-auto overscroll-y-contain">
          {tasks.map((task) => (
            <li key={task.id}>
              <Link
                href={`/agent-task/history/${task.id}`} prefetch={false}
                className="flex items-center justify-between gap-2 px-4 py-2.5 hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-5"
              >
                <div className="min-w-0 space-y-0.5">
                  <p className="truncate text-sm font-medium">{task.task}</p>
                  <time dateTime={task.startedAt} title="开始时间（北京时间）" className="block text-xs tabular-nums text-muted-foreground">
                    {formatBeijingTime(task.startedAt)}
                  </time>
                  {task.goal && (
                    <p className="line-clamp-2 break-words text-xs text-muted-foreground" title={task.goal}>目标 · {task.goal}</p>
                  )}
                </div>
                <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="px-4 py-3 text-sm text-muted-foreground sm:px-5">暂无已结束的任务。</p>
      )}
    </Card>
  );
}

export function AgentTaskClient({ apps, initialHistory }: { apps: string[]; initialHistory: RecentTask[] }) {
  const [scope, setScope] = useState<AgentTaskSelection["scope"]>("home");
  const [app, setApp] = useState("");
  const [useTextInterface, setUseTextInterface] = useState(true);
  const [goal, setGoal] = useState("");
  const [job, setJob] = useState<AgentTaskView | null>(null);
  const [history, setHistory] = useState(initialHistory);
  const [loading, setLoading] = useState(true);
  const [operation, setOperation] = useState<"start" | "stop" | null>(null);
  const [actionError, setActionError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const running = job?.status === "running";
  const runningId = running ? job.id : null;
  const canStart = !loading && !operation && !running && (scope !== "app" || apps.includes(app));

  useEffect(() => {
    if (!job || job.status === "running") return;
    const { id, task, startedAt, goal } = job;
    setHistory((previous) => {
      if (previous[0]?.id === id) return previous;
      return [{ id, task, startedAt, goal }, ...previous.filter((entry) => entry.id !== id)]
        .slice(0, AGENT_RECENT_HISTORY_LIMIT);
    });
  }, [job]);

  useEffect(() => {
    const controller = new AbortController();
    requestJob("/api/agent-tasks", { signal: controller.signal }).then((current) => {
      if (controller.signal.aborted) return;
      setJob(current);
      setUseTextInterface(current?.useTextInterface ?? true);
      setGoal(current?.goal ?? "");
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
        body: JSON.stringify({ ...(scope === "app" ? { scope, app } : { scope }), useTextInterface, goal }),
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
      <div className="min-h-0 min-w-0 space-y-4 overflow-y-auto overscroll-y-contain md:flex md:flex-col md:gap-5 md:space-y-0 md:overflow-hidden">
        <Card className="md:max-h-[calc(100%-7.25rem)] md:shrink-0 md:overflow-y-auto">
          <CardHeader className="p-4 sm:p-5">
            <CardTitle>评测范围</CardTitle>
            <CardDescription>探索式评测与批量测试共用 S50。</CardDescription>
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
                <div className="col-span-full space-y-1.5">
                  <Label htmlFor="agent-task-text-mode" className="flex cursor-pointer items-center gap-2">
                    <input
                      id="agent-task-text-mode"
                      type="checkbox"
                      checked={useTextInterface}
                      onChange={(event) => setUseTextInterface(event.target.checked)}
                      aria-describedby="agent-task-input-help"
                      className="size-4 shrink-0 accent-primary"
                    />
                    使用 S50 文字接口（ADB）
                  </Label>
                  <p id="agent-task-input-help" className="text-xs text-muted-foreground">
                    {useTextInterface ? "通过 ADB 下发文本语料。" : "在笔记本上合成并播放语料。"}
                  </p>
                </div>
                <div className="col-span-full space-y-1.5">
                  <Label htmlFor="agent-task-goal">任务目标（可选）</Label>
                  <textarea
                    id="agent-task-goal"
                    rows={3}
                    value={goal}
                    maxLength={AGENT_GOAL_MAX_LENGTH}
                    onChange={(event) => setGoal(event.target.value)}
                    aria-describedby="agent-task-goal-help"
                    placeholder="例如，寻找并点击与普通文字不重复的艺术字"
                    className="block min-h-20 w-full resize-y rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-70"
                  />
                  <p id="agent-task-goal-help" className="text-xs text-muted-foreground">
                    留空时探索评测范围内的可见操作。
                  </p>
                </div>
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
        <RecentAgentHistory tasks={history} />
      </div>

      <AgentTaskExecution job={job} loading={loading} connectionError={connectionError} />
    </div>
  );
}
