import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import type {
  AgentEvent,
  AgentStepVerdict,
  AgentTaskHistoryPage,
  AgentTaskOptions,
  AgentTaskSelection,
  AgentTaskStatus,
  AgentTaskSummary,
  AgentTaskView,
} from "./agent-task-types";
import { isFinalAgentVerification } from "./agent-task-types";
import { beijingIsoTimestamp } from "./beijing-time";
import { ensureDir, repoRoot, webDataRoot } from "./paths";
import { pythonChildEnv } from "./python-env";

type AgentTaskRecord = Omit<AgentTaskSummary, keyof AgentTaskOptions> & Partial<AgentTaskOptions> & { pid?: number };

const taskIdPattern = /^agent_[a-z0-9_-]{1,80}$/i;
const imageNamePattern = /^[a-z0-9_-][a-z0-9_.-]{0,79}\.png$/i;
const eventTypes = new Set<AgentEvent["type"]>(["entry", "discovery", "queue", "model", "screenshot", "step", "dispatch", "verification_prep", "verification", "step_error", "secperf", "result"]);
const appCatalog = new Map<string, { mtimeMs: number; apps: string[] }>();

function pythonBin(): string {
  return process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
}

export function listAgentApps(): string[] {
  const root = repoRoot();
  const config = fs.statSync(path.join(root, "configs", "packages.yaml"), { throwIfNoEntry: false });
  if (!config) return [];
  const cached = appCatalog.get(root);
  if (cached?.mtimeMs === config.mtimeMs) return cached.apps;

  const result = spawnSync(pythonBin(), ["-B", "-m", "echo_eval.runner.agent_task", "--list-apps"], {
    cwd: root,
    env: pythonChildEnv(),
    windowsHide: true,
    encoding: "utf8",
    timeout: 5000,
  });
  if (result.error || result.status !== 0) {
    console.warn("无法读取探索式评测的 App 列表", result.error ?? result.status);
    return [];
  }
  try {
    const apps: unknown = JSON.parse(result.stdout);
    if (!Array.isArray(apps) || !apps.every((app) => typeof app === "string")) return [];
    appCatalog.set(root, { mtimeMs: config.mtimeMs, apps });
    return apps;
  } catch {
    return [];
  }
}

function agentTasksRoot(): string {
  return path.join(webDataRoot(), "agent-tasks");
}

function taskDirectory(id: string): string {
  return path.join(agentTasksRoot(), id);
}

function logPath(id: string): string {
  return path.join(taskDirectory(id), "events.jsonl");
}

function stopPath(id: string): string {
  return path.join(taskDirectory(id), "stop.requested");
}

function verdictDirectory(id: string): string {
  return path.join(taskDirectory(id), "manual-verdicts");
}

function readManualVerdicts(id: string): Record<number, AgentStepVerdict> | undefined {
  const directory = verdictDirectory(id);
  const verdicts: Record<number, AgentStepVerdict> = {};
  let files: string[];
  try {
    files = fs.readdirSync(directory);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw error;
  }
  for (const file of files) {
    if (!/^[1-9]\d*\.txt$/.test(file)) continue;
    try {
      const value = fs.readFileSync(path.join(directory, file), "utf8");
      if (value === "passed" || value === "failed") verdicts[Number.parseInt(file, 10)] = value;
    } catch (error) {
      // A review can be cleared while a live poll is reading it.
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
  return verdicts;
}

export function setAgentStepVerdict(
  id: string, step: number, verdict: AgentStepVerdict | null,
): "saved" | "missing" | "pending" {
  const record = readRecord(id);
  if (!record) return "missing";
  const events = readEvents(id).filter((event) => event.step === step);
  if (!events.some((event) => event.type === "step" && event.utterance)) return "missing";
  const completed = events.some((event) => event.type === "step_error" || isFinalAgentVerification(event));
  const running = record.status === "running" && isPidAlive(record.pid);
  if (!completed && (running || !events.some((event) => event.type === "dispatch"))) return "pending";

  const directory = verdictDirectory(id);
  const filename = path.join(directory, `${step}.txt`);
  if (verdict === null) {
    fs.rmSync(filename, { force: true });
  } else {
    ensureDir(directory);
    const temporary = path.join(directory, `${randomUUID()}.tmp`);
    // Each step has its own file so simultaneous reviewers of different steps cannot overwrite each other.
    try {
      fs.writeFileSync(temporary, verdict, "utf8");
      fs.renameSync(temporary, filename);
    } finally {
      fs.rmSync(temporary, { force: true });
    }
  }
  return "saved";
}

function readRecord(id: string): AgentTaskRecord | null {
  if (!taskIdPattern.test(id)) return null;
  try {
    return JSON.parse(fs.readFileSync(path.join(taskDirectory(id), "task.json"), "utf8")) as AgentTaskRecord;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}

function writeRecord(record: AgentTaskRecord): void {
  const directory = taskDirectory(record.id);
  const temporary = path.join(directory, "task.json.tmp");
  fs.writeFileSync(temporary, JSON.stringify(record, null, 2), "utf8");
  fs.renameSync(temporary, path.join(directory, "task.json"));
}

function taskIds(): string[] {
  const directory = agentTasksRoot();
  if (!fs.existsSync(directory)) return [];
  return fs.readdirSync(directory, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && taskIdPattern.test(entry.name))
    .map((entry) => entry.name)
    .sort()
    .reverse();
}

function isPidAlive(pid: number | undefined): boolean {
  if (!pid || !Number.isSafeInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

function readEvents(id: string): AgentEvent[] {
  try {
    const text = fs.readFileSync(logPath(id), "utf8");
    const events: AgentEvent[] = [];
    for (const line of text.split(/\r?\n/)) {
      if (!line) continue;
      try {
        const event = JSON.parse(line) as AgentEvent;
        if (event && eventTypes.has(event.type) && typeof event.at === "string") events.push(event);
      } catch {
        // A poll can overlap an event write. The next poll will read the completed line.
      }
    }
    return events;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return [];
    throw error;
  }
}

function finishTask(
  record: AgentTaskRecord,
  events: AgentEvent[],
  exitCode?: number | null,
  startupError = false,
): AgentTaskRecord {
  const result = [...events].reverse().find((event) => event.type === "result");
  const outcome = result?.outcome;
  let status: AgentTaskStatus = "error";
  let reason = startupError ? "无法启动任务进程，请检查本机 Python 环境。" : "任务进程已退出，未收到最后的评测结果。";
  if (outcome === "interrupted" || outcome === "error" || outcome === "cancelled" ||
      (outcome === "succeeded" && (exitCode === undefined || exitCode === 0))) {
    status = outcome;
    reason = result?.reason || "";
  } else if (fs.existsSync(stopPath(record.id))) {
    status = "cancelled";
    reason = "任务已手动停止。";
  } else if (typeof exitCode === "number" && exitCode !== 0) {
    reason = `任务进程异常退出（退出码 ${exitCode}）。`;
  }

  const finished = new Date(result?.at || Date.now());
  const finalized: AgentTaskRecord = {
    ...taskSummary(record),
    status,
    finishedAt: beijingIsoTimestamp(Number.isFinite(finished.getTime()) ? finished : undefined),
    reason,
  };
  writeRecord(finalized);
  return finalized;
}

export function hasActiveAgentTask(): boolean {
  return taskIds().some((id) => {
    const record = readRecord(id);
    return record?.status === "running" && isPidAlive(record.pid);
  });
}

function taskSummary(record: AgentTaskRecord): AgentTaskSummary {
  const { id, task, selection, status, startedAt, finishedAt, reason, goal = "", useTextInterface = true } = record;
  return { id, task, selection, status, startedAt, finishedAt, reason, goal, useTextInterface };
}

export function listAgentTaskHistory(requestedPage: number, pageSize = 20): AgentTaskHistoryPage {
  const history: AgentTaskRecord[] = [];
  for (const id of taskIds()) {
    const record = readRecord(id);
    if (!record || (record.status === "running" && isPidAlive(record.pid))) continue;
    // The web process may have restarted before its worker's close handler ran.
    // Completed records already have a summary, so their event logs stay unloaded.
    history.push(record.status === "running" ? finishTask(record, readEvents(id)) : record);
  }

  const size = Number.isSafeInteger(pageSize) && pageSize > 0 ? pageSize : 20;
  const total = history.length;
  const totalPages = Math.max(1, Math.ceil(total / size));
  const page = Number.isSafeInteger(requestedPage) ? Math.min(totalPages, Math.max(1, requestedPage)) : 1;
  const offset = (page - 1) * size;
  return { items: history.slice(offset, offset + size).map(taskSummary), page, pageSize: size, total, totalPages };
}

export function readAgentTask(id?: string): AgentTaskView | null {
  const candidate = id ?? taskIds()[0];
  if (!candidate) return null;
  const record = readRecord(candidate);
  if (!record) return null;
  const events = readEvents(candidate);
  const current = record.status === "running" && !isPidAlive(record.pid) ? finishTask(record, events) : record;
  return {
    ...taskSummary(current),
    reason: current.status === "running" && fs.existsSync(stopPath(candidate)) ? "已请求停止，正在等待当前操作结束。" : current.reason,
    events,
    manualVerdicts: readManualVerdicts(candidate),
    stopRequested: current.status === "running" && fs.existsSync(stopPath(candidate)),
  };
}

export function agentTaskName(selection: AgentTaskSelection): string {
  return selection.scope === "app" ? selection.app : selection.scope === "home" ? "S50 首页" : "S50 设置";
}

export function startAgentTask(task: string, selection?: AgentTaskSelection, options: AgentTaskOptions = { goal: "", useTextInterface: true }): AgentTaskView {
  if (hasActiveAgentTask()) throw new Error("已有探索式评测在运行，请先等待或停止该任务。");

  const started = new Date();
  const startedAt = beijingIsoTimestamp(started);
  const id = `agent_${started.toISOString().replace(/[:.]/g, "-")}_${randomUUID()}`;
  const directory = taskDirectory(id);
  ensureDir(directory);
  const record: AgentTaskRecord = { id, task, selection, ...options, status: "running", startedAt };
  writeRecord(record);

  let stdout: number | undefined;
  let stderr: number | undefined;
  let child: ChildProcess | undefined;
  try {
    stdout = fs.openSync(logPath(id), "a");
    stderr = fs.openSync(path.join(directory, "worker.log"), "a");
    child = spawn(
      pythonBin(),
      ["-B", "-m", "echo_eval.runner.agent_task", "--run-dir", directory],
      { cwd: repoRoot(), env: pythonChildEnv(), stdio: ["pipe", stdout, stderr], windowsHide: true },
    );
    let startupError = false;
    child.once("error", () => { startupError = true; });
    child.once("close", (exitCode) => {
      try {
        const current = readRecord(id);
        if (current?.status === "running") finishTask(current, readEvents(id), exitCode, startupError);
      } catch (error) {
        console.error("无法保存探索式评测结果", id, error);
      }
    });
    child.stdin?.on("error", () => { /* The process can exit before reading its input. */ });
    record.pid = child.pid;
    writeRecord(record);
    child.stdin?.end(JSON.stringify(selection ? { ...selection, ...options } : { task }), "utf8");
  } catch (error) {
    child?.stdin?.end();
    finishTask(record, [], undefined, true);
    throw error;
  } finally {
    if (stdout !== undefined) fs.closeSync(stdout);
    if (stderr !== undefined) fs.closeSync(stderr);
  }
  return { ...taskSummary(record), events: [] };
}

export function stopAgentTask(id: string): AgentTaskView | null {
  const job = readAgentTask(id);
  if (job?.status !== "running") return job;
  fs.writeFileSync(stopPath(id), "");
  return { ...job, stopRequested: true, reason: "已请求停止，正在等待当前操作结束。" };
}

export async function readAgentTaskImage(id: string, image: string): Promise<Buffer | null> {
  if (!taskIdPattern.test(id) || !imageNamePattern.test(image) || !readRecord(id)) return null;
  if (!readEvents(id).some((event) => event.image === image &&
    (event.type === "screenshot" || event.type === "entry" || event.type === "discovery" || event.type === "step"))) return null;

  try {
    const directory = await fs.promises.realpath(taskDirectory(id));
    const root = await fs.promises.realpath(agentTasksRoot());
    const filename = await fs.promises.realpath(path.join(directory, image));
    if (path.dirname(directory) !== root || path.dirname(filename) !== directory) return null;
    return await fs.promises.readFile(filename);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}
