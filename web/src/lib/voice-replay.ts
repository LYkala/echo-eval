import childProcess from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { qualityExtras } from "./voice-quality-extras";

export type ReplayMode = "offline" | "missing" | "full";
export type Replay = ReturnType<typeof qualityExtras> & {
  id: string;
  mode: ReplayMode;
  created: number;
  status: "running" | "completed" | "failed";
  processed?: number;
  planned?: number;
  reused?: number;
  errors?: number;
  invalidEvidence?: boolean;
  invalidMixes?: number;
};

export function replayMode(value: unknown): value is ReplayMode {
  return value === "offline" || value === "missing" || value === "full";
}

const replayId = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const terminal = new Set(["failed", "passed", "cancelled", "error"]);

export class ReplayError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function directory(dir: string) {
  return fs.lstatSync(dir, {throwIfNoEntry: false})?.isDirectory() === true;
}

export function hasReplayEvidence(dir: string) {
  const batch = path.join(dir, "batch");
  return directory(path.join(dir, "cases")) && directory(batch) &&
    fs.lstatSync(path.join(batch, "summary.json"), {throwIfNoEntry:false})?.isFile() === true;
}

function json(file: string) {
  try {
    const info = fs.lstatSync(file);
    if (info.isFile() && info.size < 16 * 1024 * 1024) return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch { /* A partial or missing report is not proof of completion. */ }
}

// Only accept an existing cloud attempt. Never use run_dir, logPath or a client
// supplied path to resolve evidence, output or executable locations.
export function replayAttempt(root: string, id: string, attempt: string, start = false) {
  if (!/^job_[0-9A-Za-z_-]+$/.test(id) || !/^[1-9]\d{0,8}$/.test(attempt))
    throw new ReplayError(404, "无效的任务或批次");
  const jobRoot = path.join(root, id);
  const dir = path.join(jobRoot, "attempts", attempt);
  if (![jobRoot, path.dirname(dir), dir].every(directory)) throw new ReplayError(404, "找不到该批次");
  const job = json(path.join(jobRoot, "job.json"));
  if (job?.id !== id || job.taskType !== "dialogue-voice" || Number(attempt) > (job.remote?.attempt ?? 1))
    throw new ReplayError(404, "找不到主对话任务");
  if (start && (!terminal.has(job.status) || job.remote?.forceStopPending))
    throw new ReplayError(409, "请等待设备任务、上传和停止确认结束");
  if (start && (job.mediaPurged || !hasReplayEvidence(dir)))
    throw new ReplayError(409, "未找到本批留存的采集记录，请检查证据文件");
  return dir;
}

function alive(pid: number) {
  if (!Number.isSafeInteger(pid) || pid < 1) return false;
  try { process.kill(pid, 0); return true; }
  catch (e) { return (e as NodeJS.ErrnoException).code === "EPERM"; }
}

function count(value: unknown) {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

function readReplay(root: string, id: string): Replay | undefined {
  if (!replayId.test(id)) return;
  const run = path.join(root, id);
  if (!directory(root) || !directory(run)) return;
  const meta = json(path.join(run, "request.json"));
  if (!meta || !replayMode(meta.mode) || count(meta.created) === undefined || meta.created > Date.UTC(9999, 11, 31)) return;
  const report = path.join(run, "report");
  const result = directory(report) ? json(path.join(report, "summary.json")) : undefined;
  const exit = json(path.join(run, "exit.json"));
  const running = !exit && alive(meta.pid);
  // A restarted web server may have missed the exit callback.
  const complete = (!exit || exit.ok === true) && result?.state === "completed" && result.replay?.mode === meta.mode;
  return {
    id, mode: meta.mode, created: meta.created, status: running ? "running" : complete ? "completed" : "failed",
    processed: count(result?.processed_rounds), planned: count(result?.planned_rounds),
    reused: count(result?.replay?.reused), errors: count(result?.replay?.model_errors),
    invalidMixes: count(result?.replay?.invalid_mixes), invalidEvidence: exit?.code === 2,
    ...(!running && complete && qualityExtras(result, result.independent?.played)),
  };
}

export function listReplays(dir: string): Replay[] {
  const root = path.join(dir, "replays");
  if (!directory(root)) return [];
  return fs.readdirSync(root).map(id => readReplay(root, id)).filter((r): r is Replay => !!r)
    .sort((a, b) => b.created - a.created);
}

export function replayDownload(dir: string, id: string, file: string) {
  const root = path.join(dir, "replays");
  if (!["turns.html", "turns.csv", "ASR待复核.csv", "summary.json"].includes(file) ||
      readReplay(root, id)?.status !== "completed") return;
  const target = path.join(root, id, "report", file);
  if (fs.lstatSync(target, {throwIfNoEntry:false})?.isFile()) return target;
}

export function startReplay(dir: string, mode: ReplayMode, python: string, cwd: string, env: NodeJS.ProcessEnv) {
  if (!replayMode(mode)) throw new ReplayError(400, "请选择有效的评分范围");
  const root = path.join(dir, "replays");
  fs.mkdirSync(root, {recursive:true});
  if (!directory(root)) throw new ReplayError(409, "复算目录不可用");
  // Reserve only the synchronous check-and-launch section. The persisted PID
  // prevents duplicate launches across web processes and server restarts.
  const lock = path.join(root, ".launching");
  try { fs.mkdirSync(lock); }
  catch (e) {
    if ((e as NodeJS.ErrnoException).code === "EEXIST") throw new ReplayError(409, "本批正在启动复算");
    throw e;
  }
  try {
    if (listReplays(dir).some(r => r.status === "running"))
      throw new ReplayError(409, "本批已有复算任务，请等待完成");
    const id = randomUUID();
    const run = path.join(root, id);
    fs.mkdirSync(run, {mode:0o700});
    const request = path.join(run, "request.json");
    const meta = {mode, created: Date.now()};
    fs.writeFileSync(request, JSON.stringify(meta), {flag:"wx"});
    const child = childProcess.spawn(python, ["-B", "-m", "echo_eval.judge.dialogue_replay", dir, "--mode", mode,
      "--output", path.join(run, "report")], {cwd, env, windowsHide:true, stdio:"ignore"});
    const finish = (code: number | null) => {
      // Python normally removes its working copies. A killed process cannot.
      // Limit cleanup to its own UUID and TemporaryDirectory prefix.
      try {
        if (directory(root) && directory(run)) {
          for (const name of fs.readdirSync(run)) {
            if (/^evidence-[a-z0-9_]{8}$/.test(name) && directory(path.join(run, name)))
              fs.rmSync(path.join(run, name), {recursive:true, force:true});
          }
        }
      } catch { console.warn("复算临时证据清理失败", id); }
      try { fs.writeFileSync(path.join(run, "exit.json"), JSON.stringify({ok:code === 0, code}), {flag:"wx"}); }
      catch { /* readReplay also handles a lost exit callback. */ }
    };
    child.once("error", () => finish(null));
    child.once("close", finish);
    if (!child.pid) throw new ReplayError(500, "复算服务启动失败，请检查服务器 Python 环境");
    try { fs.writeFileSync(request, JSON.stringify({...meta, pid:child.pid})); }
    catch (e) { child.kill(); throw e; }
    return id;
  } finally {
    fs.rmdirSync(lock);
  }
}
