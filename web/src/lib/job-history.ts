import fs from "node:fs";
import path from "node:path";
import type { JobCaseResult, JobMeta, JobProgress } from "./jobs";
import { repoRoot, safeId } from "./paths";

type StoredJob = JobMeta & { kind?: string };
type BatchSummary = { excel?: string; results?: JobCaseResult[] };

const finished = new Set(["passed", "failed", "error", "cancelled"]);
const captureName = /^\d{8}_\d{6}_[\p{L}\p{N}_.-]+$/u;
const batchName = /^batch_\d{8}_\d{6}$/;

export function recordedSummaryPaths(current: string | undefined, log: string): string[] {
  const paths = new Set(current ? [current] : []);
  for (const match of log.matchAll(/^summary_path:[ \t]+(.+)$/gm)) paths.add(match[1].trim());
  return [...paths].filter((filename) => path.basename(filename) === "summary.json" && batchName.test(path.basename(path.dirname(filename))));
}

export function batchBelongsToJob(filename: string, current: string | undefined, dataset: string | undefined, jobDir: string): boolean {
  return filename === current || (typeof dataset === "string" && dataset.length > 0 &&
    path.relative(jobDir, path.dirname(path.resolve(dataset))) === "");
}

export class JobHistoryError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

function readJson<T>(filename: string): T | undefined {
  if (!fs.lstatSync(filename, { throwIfNoEntry: false })?.isFile()) return undefined;
  return JSON.parse(fs.readFileSync(filename, "utf8")) as T;
}

function verifiedOutputDir(root: string, filename: string | undefined, basename: RegExp): string | undefined {
  if (typeof filename !== "string" || !path.isAbsolute(filename)) return undefined;
  const dir = path.resolve(filename);
  const relative = path.relative(root, dir);
  if (!relative || relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    return undefined;
  }
  if (["web", "precondition_cache"].includes(relative.split(path.sep)[0].toLowerCase())) return undefined;
  if (!basename.test(path.basename(dir)) || !fs.lstatSync(dir, { throwIfNoEntry: false })?.isDirectory()) {
    return undefined;
  }
  // Refuse paths redirected by a link or junction before recursive removal.
  return path.relative(dir, fs.realpathSync(dir)) === "" ? dir : undefined;
}

function collectOutputs(root: string, directory: string, job: StoredJob): Set<string> {
  const outputs = new Set<string>();
  const progress = readJson<JobProgress>(path.join(directory, "progress.json")) ?? job.progress;
  const captures = [...(job.results ?? []), ...(progress?.cases ?? [])];
  const log = path.join(directory, "run.log");
  const logText = fs.lstatSync(log, { throwIfNoEntry: false })?.isFile() ? fs.readFileSync(log, "utf8") : "";

  for (const filename of recordedSummaryPaths(job.summaryPath, logText)) {
    const batchDir = verifiedOutputDir(root, path.dirname(filename), batchName);
    if (!batchDir) continue;
    const summary = readJson<BatchSummary>(path.join(batchDir, "summary.json"));
    if (!summary) continue;
    // Old reruns are discoverable in run.log. Verify their dataset snapshot
    // belongs to this job before treating them as owned outputs.
    if (!batchBelongsToJob(filename, job.summaryPath, summary.excel, directory)) continue;
    outputs.add(batchDir);
    captures.push(...(summary.results ?? []));
  }

  for (const capture of captures) {
    const dir = verifiedOutputDir(root, capture?.run_dir, captureName);
    if (dir) outputs.add(dir);
  }
  return outputs;
}

function directoryKey(directory: string): string {
  return process.platform === "win32" ? directory.toLowerCase() : directory;
}

export function deleteJobHistory(id: string): { deleted: true; warning?: string } {
  if (id !== safeId(id) || id === "." || id === "..") throw new JobHistoryError("任务不存在", 404);
  const artifacts = path.join(fs.realpathSync(repoRoot()), "artifacts");
  const jobs = path.join(artifacts, "web", "jobs");
  const directory = path.join(jobs, id);
  if (!fs.lstatSync(directory, { throwIfNoEntry: false })?.isDirectory() ||
      path.relative(directory, fs.realpathSync(directory)) !== "") {
    throw new JobHistoryError("任务不存在", 404);
  }
  const job = readJson<StoredJob>(path.join(directory, "job.json"));
  if (!job || job.id !== id || job.kind === "precondition_calibrate") throw new JobHistoryError("任务不存在", 404);
  if (job.demo) throw new JobHistoryError("演示任务不能删除", 409);
  if (job.remote?.forceStopPending) throw new JobHistoryError("请先确认现场已停止，再删除任务", 409);
  if (!finished.has(job.status)) throw new JobHistoryError("请在任务结束或停止后删除", 409);

  const outputs = collectOutputs(artifacts, directory, job);
  const shared = new Set<string>();
  let ownershipVerified = true;
  for (const entry of fs.readdirSync(jobs, { withFileTypes: true })) {
    if (outputs.size === 0) break;
    if (!entry.isDirectory() || entry.name === id) continue;
    try {
      const otherDir = path.join(jobs, entry.name);
      const other = readJson<StoredJob>(path.join(otherDir, "job.json"));
      if (!other) continue;
      for (const output of collectOutputs(artifacts, otherDir, other)) shared.add(directoryKey(output));
    } catch (error) {
      ownershipVerified = false;
      console.warn("无法检查其他任务的产物引用", entry.name, error);
      break;
    }
  }

  // Detach the history entry atomically before removing its files. If the
  // rename fails, all of the task's records and artifacts are still intact.
  const detached = fs.mkdtempSync(path.join(path.dirname(jobs), ".deleted-run-"));
  try {
    fs.renameSync(directory, path.join(detached, id));
  } catch (error) {
    fs.rmdirSync(detached);
    throw error;
  }

  const protectedPaths = [...shared];
  const exclusive = ownershipVerified ? [...outputs].filter((dir) => {
    const key = directoryKey(dir);
    return !protectedPaths.some((other) => (
      key === other || key.startsWith(other + path.sep) || other.startsWith(key + path.sep)
    ));
  }) : [];
  let remaining = 0;
  for (const target of [detached, ...exclusive]) {
    try {
      const stats = fs.lstatSync(target, { throwIfNoEntry: false });
      if (!stats) continue;
      if (!stats.isDirectory() || path.relative(target, fs.realpathSync(target)) !== "") {
        throw new Error("目标目录位置已变化");
      }
      fs.rmSync(target, { recursive: true, force: true, maxRetries: 2 });
    } catch (error) {
      remaining++;
      console.warn("历史任务目录清理失败", target, error);
    }
  }
  const warnings = [];
  if (!ownershipVerified) warnings.push("无法核实关联产物的归属，已保留产物");
  if (remaining > 0) warnings.push(`${remaining} 个目录未能清理`);
  return { deleted: true, warning: warnings.join("。") || undefined };
}
