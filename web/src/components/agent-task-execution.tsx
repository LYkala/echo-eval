import Image from "next/image";
import { ArrowUpRight } from "lucide-react";
import type { AgentEvent, AgentTaskView } from "@/lib/agent-task-types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const statusLabels: Record<AgentTaskView["status"], string> = {
  queued: "等待设备领取",
  running: "执行中",
  succeeded: "已完成",
  interrupted: "已中断",
  error: "执行异常",
  cancelled: "已停止",
};

const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit", fractionalSecondDigits: 3, hourCycle: "h23",
});
const dateTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

function duration(ms: number) {
  return ms < 1000 ? `${ms} 毫秒` : `${(ms / 1000).toFixed(2)} 秒`;
}

function phaseBadge(status: AgentTaskView["status"]) {
  if (status === "running") return "running";
  if (status === "succeeded") return "pass";
  if (status === "error" || status === "interrupted") return "fail";
  return "secondary";
}

export function AgentTaskStatusBadge({ status }: { status: AgentTaskView["status"] }) {
  return <Badge variant={phaseBadge(status)}>{statusLabels[status]}</Badge>;
}

export function formatAgentTaskDateTime(value: string): string {
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? value : dateTime.format(time);
}

type Attempt = { screenshot?: AgentEvent; verification?: AgentEvent };
type Step = { number: number; generated?: AgentEvent; dispatch?: AgentEvent; attempts: Map<number, Attempt> };

function buildTimeline(events: AgentEvent[]) {
  const steps = new Map<number, Step>();
  let initial: AgentEvent | undefined;
  let result: AgentEvent | undefined;

  for (const item of events) {
    if (item.type === "result") result = item;
    if (item.type === "screenshot" && item.step === 0) initial = item;
    if (!item.step || item.step < 1) continue;
    let step = steps.get(item.step);
    if (!step) {
      step = { number: item.step, attempts: new Map() };
      steps.set(item.step, step);
    }
    if (item.type === "step") step.generated = item;
    if (item.type === "dispatch") step.dispatch = item;
    if ((item.type === "screenshot" || item.type === "verification") && item.attempt) {
      const attempt = step.attempts.get(item.attempt) ?? {};
      attempt[item.type] = item;
      step.attempts.set(item.attempt, attempt);
    }
  }

  return { initial, result, steps: Array.from(steps.values()) };
}

function Screenshot({ id, image, label }: { id: string; image: string; label: string }) {
  const url = `/api/agent-tasks/${encodeURIComponent(id)}/images/${encodeURIComponent(image)}`;
  return (
    <a href={url} target="_blank" rel="noreferrer" aria-label={`查看${label}原图`} className="group relative block overflow-hidden rounded-lg border bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <Image unoptimized src={url} alt={label} width={1920} height={1200} className="h-auto w-full" />
      <span className="absolute top-2 right-2 rounded-md border bg-card/95 p-1.5 text-muted-foreground shadow-sm group-hover:text-primary" aria-hidden="true"><ArrowUpRight className="size-4" /></span>
    </a>
  );
}

function StepLog({ id, step, running }: { id: string; step: Step; running: boolean }) {
  const attempts = Array.from(step.attempts.entries());
  const latest = attempts.at(-1)?.[1].verification;
  const passed = latest?.outcome === "passed";
  const completed = passed || (latest?.outcome === "failed" && latest.attempt === 4);
  return (
    <li className="space-y-4 border-t px-5 py-4 sm:px-6">
      <div className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="min-w-0 [overflow-wrap:anywhere] text-base font-semibold">第 {step.number} 步 <span className="font-normal text-muted-foreground">·</span> {step.generated?.utterance}</h3>
          {passed && <Badge variant="pass">验证通过</Badge>}
          {latest?.outcome === "failed" && latest.attempt === 4 && <Badge variant="fail">连续四次未达成</Badge>}
        </div>
        {step.generated?.expected && <p className="break-words text-sm text-muted-foreground">预期效果 · {step.generated.expected}</p>}
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
          {step.generated && <span>生成时间 <time dateTime={step.generated.at}>{clock.format(new Date(step.generated.at))}</time></span>}
          {step.dispatch && <span>下发完成 <time dateTime={step.dispatch.at}>{clock.format(new Date(step.dispatch.at))}</time></span>}
          {step.dispatch?.elapsedMs != null && <span>下发耗时 {duration(step.dispatch.elapsedMs)}</span>}
          {completed && latest?.elapsedMs != null && <span>执行至验证完成 {duration(latest.elapsedMs)}</span>}
        </div>
      </div>
      {attempts.length > 0 ? (
        <ol aria-label={`第 ${step.number} 步验证截图`} className="grid min-w-0 gap-3 sm:grid-cols-2">
          {attempts.map(([number, { screenshot, verification }]) => {
            const shot = screenshot?.image ?? verification?.image;
            return (
              <li key={number} className="min-w-0 space-y-2.5 rounded-lg border bg-accent/20 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="text-sm font-semibold">第 {number} 次验证</h4>
                  <Badge variant={verification ? (verification.outcome === "passed" ? "pass" : "fail") : "secondary"}>
                    {verification ? (verification.outcome === "passed" ? "达成" : "未达成") : running ? "评判中" : "验证未完成"}
                  </Badge>
                </div>
                {shot && <Screenshot id={id} image={shot} label={`第 ${step.number} 步第 ${number} 次验证截图`} />}
                <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums text-muted-foreground">
                  {screenshot && <span>截图时间 <time dateTime={screenshot.at}>{clock.format(new Date(screenshot.at))}</time></span>}
                  {verification && <span>验证时间 <time dateTime={verification.at}>{clock.format(new Date(verification.at))}</time></span>}
                  {verification?.elapsedMs != null && <span>执行至验证 {duration(verification.elapsedMs)}</span>}
                </div>
                {verification?.reason && <p className="[overflow-wrap:anywhere] text-sm text-muted-foreground">{verification.reason}</p>}
              </li>
            );
          })}
        </ol>
      ) : running ? <p className="text-sm text-muted-foreground">等待执行和截图</p> : null}
    </li>
  );
}

export function AgentTaskExecution({ job, loading = false, connectionError = "" }: {
  job: AgentTaskView | null;
  loading?: boolean;
  connectionError?: string;
}) {
  const running = job?.status === "running";
  const timeline = buildTimeline(job?.events ?? []);

  return (
    <Card className="min-w-0">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>执行记录</CardTitle>
          {job && <AgentTaskStatusBadge status={job.status} />}
        </div>
        {job && (
          <>
            <CardDescription className="whitespace-pre-wrap [overflow-wrap:anywhere]">{job.task}</CardDescription>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
              <span>{job.status === "queued" ? "提交" : "开始"} <time dateTime={job.startedAt}>{formatAgentTaskDateTime(job.startedAt)}</time></span>
              {job.finishedAt && <span>结束 <time dateTime={job.finishedAt}>{formatAgentTaskDateTime(job.finishedAt)}</time></span>}
              {job.agentId && <span>设备 {job.agentId}</span>}
              {timeline.result?.elapsedMs != null && <span>总耗时 {duration(timeline.result.elapsedMs)}</span>}
            </div>
          </>
        )}
        <div aria-live="polite" className="empty:hidden">
          {job && (job.reason || timeline.result?.reason) && <p className="mt-1 [overflow-wrap:anywhere] text-sm">{job.reason || timeline.result?.reason}</p>}
          {connectionError && <p role="status" className="mt-1 text-sm text-destructive">{connectionError}</p>}
        </div>
      </CardHeader>
      {job ? (
        <>
          {timeline.initial?.image && (
            <div className="space-y-2.5 border-t px-5 py-4 sm:px-6">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-sm font-semibold">S50 初始截图</h3>
                <time dateTime={timeline.initial.at} className="text-xs tabular-nums text-muted-foreground">{clock.format(new Date(timeline.initial.at))}</time>
              </div>
              <div className="max-w-md"><Screenshot id={job.id} image={timeline.initial.image} label="S50 初始截图" /></div>
            </div>
          )}
          {timeline.steps.length > 0 && <ol aria-label="执行步骤">{timeline.steps.map((step) => <StepLog key={step.number} id={job.id} step={step} running={running} />)}</ol>}
          {running && <p role="status" className="border-t px-5 py-4 text-sm text-muted-foreground sm:px-6">{job.stopRequested ? "正在等待现场设备停止…" : timeline.initial ? "正在执行任务…" : "正在获取 S50 截图…"}</p>}
        </>
      ) : <CardContent><p role="status" className="rounded-lg border border-dashed px-4 py-9 text-center text-sm text-muted-foreground">{loading ? "正在读取执行记录…" : "开始执行后会在这里显示语料、截图和耗时。"}</p></CardContent>}
    </Card>
  );
}
