import fs from "node:fs/promises";
import path from "node:path";
import type { AgentEvent, AgentTaskHistoryPage, AgentTaskStatus, AgentTaskSummary, AgentTaskView } from "./agent-task-types";
import { cloudMode } from "./cloud-mode";
import { cancelJob, jobDir, listJobs, queueCloudAgentTask, readJob, type JobMeta } from "./jobs";

const taskIdPattern = /^job_[0-9A-Za-z_-]{1,96}$/;
const maxSteps = 12;
const maxAttempts = 4;
const maxEvents = 2 + maxSteps * (2 + 2 * maxAttempts);
const imageNamePattern = /^(?:initial|step-(?:0[1-9]|1[0-2])-attempt-0[1-4])\.png$/;
const statusByJob: Record<JobMeta["status"], AgentTaskStatus> = {
  queued: "queued", running: "running", passed: "succeeded",
  failed: "interrupted", error: "error", cancelled: "cancelled",
};

function integerInRange(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= min && value <= max;
}

function eventText(value: unknown, max: number): value is string {
  return typeof value === "string" && value.length <= max * 2 && Array.from(value).length <= max &&
    value.trim().length > 0 && !value.includes("\0");
}

export function agentTaskImagePath(job: JobMeta, image: string): string | null {
  if (job.taskType !== "agent-task" || !job.remote || !imageNamePattern.test(image)) return null;
  return path.join(jobDir(job.id), "attempts", String(job.remote.attempt), "agent-task", image);
}

function parseEvent(value: unknown): AgentEvent | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  const { type, at, step, attempt, image, outcome, elapsedMs, utterance, expected, reason } = row;
  if (!eventText(at, 60) || !Number.isFinite(Date.parse(at))) return null;
  if (elapsedMs !== undefined && !integerInRange(elapsedMs, 0, Number.MAX_SAFE_INTEGER)) return null;
  const timing = { at, ...(typeof elapsedMs === "number" ? { elapsedMs } : {}) };

  if (type === "result") {
    if (outcome !== "succeeded" && outcome !== "interrupted" && outcome !== "cancelled" && outcome !== "error") {
      return null;
    }
    if (step !== undefined && !integerInRange(step, 1, maxSteps)) return null;
    if (typeof reason !== "string" || !reason.trim() || reason.includes("\0")) return null;
    return { type, ...timing, ...(typeof step === "number" ? { step } : {}), outcome, reason: reason.slice(0, 2000) };
  }

  if (type === "screenshot" && step === 0 && attempt === undefined && image === "initial.png") {
    return { type, ...timing, step, image };
  }
  if (!integerInRange(step, 1, maxSteps)) return null;
  if (type === "step" && eventText(utterance, 120) && eventText(expected, 300)) {
    return { type, ...timing, step, utterance, expected };
  }
  if (type === "dispatch") return { type, ...timing, step };
  if (!integerInRange(attempt, 1, maxAttempts)) return null;
  const expectedImage = `step-${String(step).padStart(2, "0")}-attempt-${String(attempt).padStart(2, "0")}.png`;
  if (image !== expectedImage) return null;
  if (type === "screenshot") return { type, ...timing, step, attempt, image };
  if (type === "verification" && (outcome === "passed" || outcome === "failed") && eventText(reason, 600)) {
    return { type, ...timing, step, attempt, image, outcome, reason };
  }
  return null;
}

export function mergeAgentTaskEvents(previous: AgentEvent[], incoming: unknown): AgentEvent[] | null {
  if (!Array.isArray(incoming) || incoming.length > maxEvents) return null;
  const next: AgentEvent[] = [];
  for (const [index, value] of incoming.entries()) {
    const event = parseEvent(value);
    if (!event || (event.type === "result" && index !== incoming.length - 1)) return null;
    if (index < previous.length && JSON.stringify(previous[index]) !== JSON.stringify(event)) return null;
    next.push(event);
  }
  return next.length > previous.length ? next : previous;
}

export function agentTaskResult(events: AgentEvent[]): AgentEvent | undefined {
  const last = events.at(-1);
  return last?.type === "result" ? last : undefined;
}

function toSummary(job: JobMeta): AgentTaskSummary | null {
  if (job.taskType !== "agent-task" || !job.agentTask) return null;
  const status = statusByJob[job.status];
  const result = agentTaskResult(job.agentTask.events);
  return {
    id: job.id, task: job.agentTask.task, status, startedAt: job.startedAt ?? job.createdAt,
    finishedAt: job.finishedAt,
    agentId: job.remote?.targetAgentId ?? job.remote?.agentId,
    reason: job.note || job.error || (result?.outcome === status ? result?.reason : undefined),
  };
}

function toView(job: JobMeta): AgentTaskView | null {
  const summary = toSummary(job);
  if (!summary || !job.agentTask) return null;
  return {
    ...summary, events: job.agentTask.events,
    stopRequested: summary.status === "running" && job.remote?.command === "stop",
  };
}

function findAgentTask(id: string): JobMeta | null {
  if (!taskIdPattern.test(id)) return null;
  const job = readJob(id, { includeAgentTasks: true });
  return job?.taskType === "agent-task" ? job : null;
}

export function startCloudAgentTask(task: string, agentId?: string): AgentTaskView {
  if (!cloudMode()) throw new Error("任务式评测需要云端运行模式");
  if (!eventText(task, 1000)) throw new Error("请输入 1 到 1000 个字符的任务");
  const active = listJobs({ includeMetrics: false, includeAgentTasks: true }).find(
    (job) => job.taskType === "agent-task" && (job.status === "queued" || job.status === "running"),
  );
  if (active) throw new Error("已有任务式评测在运行，请先等待或停止该任务。");
  return toView(queueCloudAgentTask(task, agentId))!;
}

export function readCloudAgentTask(id?: string): AgentTaskView | null {
  const job = id === undefined
    ? listJobs({ includeMetrics: false, includeAgentTasks: true }).find((entry) => entry.taskType === "agent-task")
    : findAgentTask(id);
  return job ? toView(job) : null;
}

export function listCloudAgentTaskHistory(requestedPage: number, pageSize = 20): AgentTaskHistoryPage {
  const history = listJobs({ includeMetrics: false, includeAgentTasks: true }).flatMap((job) => {
    if (job.status === "queued" || job.status === "running") return [];
    const task = toSummary(job);
    return task ? [task] : [];
  });
  const size = Number.isSafeInteger(pageSize) && pageSize > 0 ? pageSize : 20;
  const total = history.length;
  const totalPages = Math.max(1, Math.ceil(total / size));
  const page = Number.isSafeInteger(requestedPage) ? Math.min(totalPages, Math.max(1, requestedPage)) : 1;
  const offset = (page - 1) * size;
  return { items: history.slice(offset, offset + size), page, pageSize: size, total, totalPages };
}

export function stopCloudAgentTask(id: string): AgentTaskView | null {
  if (!findAgentTask(id)) return null;
  const job = cancelJob(id, { includeAgentTasks: true });
  return job ? toView(job) : null;
}

export async function readCloudAgentTaskImage(id: string, image: string): Promise<Buffer | null> {
  const job = findAgentTask(id);
  const file = job && agentTaskImagePath(job, image);
  if (!file) return null;
  try {
    return await fs.readFile(file);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}
