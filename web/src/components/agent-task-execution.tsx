import Image from "next/image";
import { ArrowUpRight } from "lucide-react";
import type { AgentCoverage, AgentEvent, AgentTaskView } from "@/lib/agent-task-types";
import { SecPerfCloudStatus } from "@/components/secperf-cloud-status";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const statusLabels: Record<AgentTaskView["status"], string> = {
  queued: "排队中",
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
type Step = { number: number; generated?: AgentEvent; dispatch?: AgentEvent; secperf?: AgentEvent; attempts: Map<number, Attempt> };
type TimelineItem = { kind: "entry" | "discovery"; event: AgentEvent } | { kind: "step"; step: Step };

function buildTimeline(events: AgentEvent[]) {
  const steps = new Map<number, Step>();
  const items: TimelineItem[] = [];
  let startup: AgentEvent | undefined;
  let initial: AgentEvent | undefined;
  let result: AgentEvent | undefined;
  let coverage: AgentCoverage | undefined;

  for (const item of events) {
    coverage = item.coverage ?? coverage;
    if (item.type === "result") {
      result = item;
      continue;
    }
    if (item.type === "entry" && item.phase === "initial") {
      startup = item;
      continue;
    }
    if (item.type === "entry" || item.type === "discovery") {
      const previous = items.at(-1);
      if (item.type === "entry" && item.outcome && previous?.kind === "entry"
          && !previous.event.outcome && previous.event.utterance === item.utterance) {
        previous.event = item;
      } else {
        items.push({ kind: item.type, event: item });
      }
      continue;
    }
    if (item.type === "screenshot" && item.step === 0) {
      initial = item;
      continue;
    }
    if (!item.step || item.step < 1) continue;
    let step = steps.get(item.step);
    if (!step) {
      step = { number: item.step, attempts: new Map() };
      steps.set(item.step, step);
      items.push({ kind: "step", step });
    }
    if (item.type === "step") step.generated = item;
    if (item.type === "dispatch") step.dispatch = item;
    if (item.type === "secperf") step.secperf = item;
    if ((item.type === "screenshot" || item.type === "verification") && item.attempt) {
      const attempt = step.attempts.get(item.attempt) ?? {};
      attempt[item.type] = item;
      step.attempts.set(item.attempt, attempt);
    }
  }

  return { startup, initial, result, coverage, items };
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
  const completed = passed || latest?.attempt === 4;
  return (
    <li className="space-y-4 border-t px-5 py-4 sm:px-6">
      <div className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="min-w-0 [overflow-wrap:anywhere] text-base font-semibold">第 {step.number} 步 <span className="font-normal text-muted-foreground">·</span> {step.generated?.utterance}</h3>
          {passed && <Badge variant="pass">验证通过</Badge>}
          {latest?.outcome === "failed" && latest.attempt === 4 && <Badge variant="fail">未达成</Badge>}
          {latest?.outcome === "inconclusive" && latest.attempt === 4 && <Badge variant="secondary">证据不足</Badge>}
        </div>
        {step.generated?.expected && <p className="break-words text-sm text-muted-foreground">预期效果 · {step.generated.expected}</p>}
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
          {step.generated && <span>生成时间 <time dateTime={step.generated.at}>{clock.format(new Date(step.generated.at))}</time></span>}
          {step.dispatch && <span>下发完成 <time dateTime={step.dispatch.at}>{clock.format(new Date(step.dispatch.at))}</time></span>}
          {step.dispatch?.elapsedMs != null && <span>下发耗时 {duration(step.dispatch.elapsedMs)}</span>}
          {completed && latest?.elapsedMs != null && <span>执行至验证完成 {duration(latest.elapsedMs)}</span>}
        </div>
        {step.secperf?.cloud && <SecPerfCloudStatus evidence={step.secperf.cloud} />}
        {step.secperf?.error && (
          <p className="break-words text-xs text-muted-foreground">SecPerf 读取失败 · {step.secperf.error}</p>
        )}
      </div>
      {step.generated?.image && (
        <div className="max-w-sm space-y-2">
          <h4 className="text-sm font-semibold">操作前截图</h4>
          <Screenshot id={id} image={step.generated.image} label={`第 ${step.number} 步操作前截图`} />
        </div>
      )}
      {attempts.length > 0 ? (
        <ol aria-label={`第 ${step.number} 步验证截图`} className="grid min-w-0 gap-3 sm:grid-cols-2">
          {attempts.map(([number, { screenshot, verification }]) => {
            const shot = screenshot?.image ?? verification?.image;
            const outcome = verification?.outcome;
            const verdict = outcome === "passed" ? "达成" : outcome === "failed" ? "未达成" : "证据不足";
            return (
              <li key={number} className="min-w-0 space-y-2.5 rounded-lg border bg-accent/20 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="text-sm font-semibold">第 {number} 次验证</h4>
                  <Badge variant={outcome === "passed" ? "pass" : outcome === "failed" ? "fail" : "secondary"}>
                    {verification ? verdict : running ? "评判中" : "验证未完成"}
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

const coverageLabels: ReadonlyArray<[keyof AgentCoverage, string]> = [
  ["discovered", "发现操作"],
  ["executed", "已执行"],
  ["passed", "通过"],
  ["failed", "未达成"],
  ["inconclusive", "证据不足"],
  ["skipped", "跳过"],
];

function EntryLog({ id, event, duplicateImage }: { id: string; event: AgentEvent; duplicateImage?: string }) {
  const title = event.phase === "restore" ? "恢复评测范围" : "进入评测范围";
  return (
    <div className="space-y-2 rounded-lg border bg-accent/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        {event.outcome === "failed" && <Badge variant="fail">未进入</Badge>}
        {event.outcome === "passed" && <Badge variant="pass">已就绪</Badge>}
      </div>
      {event.utterance && <p className="text-sm">入口语料 · {event.utterance}</p>}
      {event.reason && <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">{event.reason}</p>}
      <time dateTime={event.at} className="block text-xs tabular-nums text-muted-foreground">{clock.format(new Date(event.at))}</time>
      {event.image && event.image !== duplicateImage && (
        <div className="max-w-sm"><Screenshot id={id} image={event.image} label={`${title}截图`} /></div>
      )}
    </div>
  );
}

function DiscoveryLog({ id, event }: { id: string; event: AgentEvent }) {
  const candidates = event.candidates ?? [];
  return (
    <details className="rounded-lg border bg-accent/20">
      <summary className="cursor-pointer rounded-lg px-3 py-2.5 text-sm font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        发现 {candidates.length} 项可见操作
        {event.page && <span className="ml-2 font-normal text-muted-foreground">· {event.page}</span>}
        <time dateTime={event.at} className="ml-2 text-xs font-normal tabular-nums text-muted-foreground">{clock.format(new Date(event.at))}</time>
      </summary>
      <div className="space-y-3 border-t p-3">
        {event.image && <div className="max-w-sm"><Screenshot id={id} image={event.image} label="控件识别截图" /></div>}
        {event.reason && <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">{event.reason}</p>}
        {candidates.length > 0 && (
          <ul className="divide-y" aria-label="已识别操作">
            {candidates.map((candidate, index) => (
              <li key={index} className="space-y-1 py-2 first:pt-0 last:pb-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <p className="text-sm font-medium [overflow-wrap:anywhere]">{candidate.target} · {candidate.action === "scroll" ? "滑动" : "点击"}</p>
                  {candidate.blockedReason && <Badge variant="secondary">跳过</Badge>}
                </div>
                <p className="text-sm [overflow-wrap:anywhere]">{candidate.utterance}</p>
                <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{candidate.blockedReason || candidate.expected}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </details>
  );
}

export function AgentTaskExecution({ job, loading = false, connectionError = "" }: {
  job: AgentTaskView | null;
  loading?: boolean;
  connectionError?: string;
}) {
  const running = job?.status === "running" || job?.status === "queued";
  const timeline = buildTimeline(job?.events ?? []);
  const { coverage } = timeline;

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
              {job.agentId && <span>现场设备 {job.agentId}</span>}
              <span>{job.status === "queued" ? "排队" : "开始"} <time dateTime={job.startedAt}>{formatAgentTaskDateTime(job.startedAt)}</time></span>
              {job.finishedAt && <span>结束 <time dateTime={job.finishedAt}>{formatAgentTaskDateTime(job.finishedAt)}</time></span>}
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
          {coverage && (
            <dl aria-label="评测结果" className="grid grid-cols-2 gap-3 border-t px-5 py-4 min-[480px]:grid-cols-3 sm:px-6 lg:grid-cols-6">
              {coverageLabels.map(([field, label]) => (
                <div key={field} className="space-y-1">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="text-lg font-semibold tabular-nums">{coverage[field]}</dd>
                </div>
              ))}
            </dl>
          )}
          {timeline.startup && <div className="border-t px-5 py-4 sm:px-6"><EntryLog id={job.id} event={timeline.startup} duplicateImage={timeline.initial?.image} /></div>}
          {timeline.initial?.image && (
            <div className="space-y-2.5 border-t px-5 py-4 sm:px-6">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-sm font-semibold">S50 初始截图</h3>
                <time dateTime={timeline.initial.at} className="text-xs tabular-nums text-muted-foreground">{clock.format(new Date(timeline.initial.at))}</time>
              </div>
              <div className="max-w-md"><Screenshot id={job.id} image={timeline.initial.image} label="S50 初始截图" /></div>
            </div>
          )}
          {timeline.items.length > 0 && (
            <ol aria-label="执行过程">
              {timeline.items.map((item, index) => {
                if (item.kind === "step") return <StepLog key={`step-${item.step.number}`} id={job.id} step={item.step} running={running} />;
                return (
                  <li key={`${item.kind}-${index}`} className="border-t px-5 py-4 sm:px-6">
                    {item.kind === "entry" ? <EntryLog id={job.id} event={item.event} /> : <DiscoveryLog id={job.id} event={item.event} />}
                  </li>
                );
              })}
            </ol>
          )}
          {running && <p role="status" className="border-t px-5 py-4 text-sm text-muted-foreground sm:px-6">{job.stopRequested ? "正在停止任务…" : job.status === "queued" ? "等待现场 Agent 领取…" : timeline.initial ? "正在执行任务…" : "正在获取 S50 截图…"}</p>}
        </>
      ) : <CardContent><p role="status" className="rounded-lg border border-dashed px-4 py-9 text-center text-sm text-muted-foreground">{loading ? "正在读取执行记录…" : "开始执行后会在这里显示语料、截图和耗时。"}</p></CardContent>}
    </Card>
  );
}
