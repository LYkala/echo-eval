import { readFile } from "node:fs/promises";
import path from "node:path";
import { batchBelongsToJob, recordedSummaryPaths } from "./job-history";
import type { JobMeta } from "./jobs";
import { jobsRoot, safeId } from "./paths";
import { runPythonModule } from "./python-settings";

type BatchRecord = { excel?: string; results?: { run_dir?: string }[] };

async function readIfPresent(filename: string): Promise<string> {
  try {
    return await readFile(filename, "utf8");
  } catch (error) {
    const code = (error as NodeJS.ErrnoException | undefined)?.code;
    if (code === "ENOENT" || code === "ENOTDIR") return "";
    throw error;
  }
}

async function recordedCaptureDirs(job: JobMeta): Promise<string[] | null> {
  const jobDir = path.join(jobsRoot(), safeId(job.id));
  // The cloud retains evidence for every attempt, even after result rows are overwritten.
  const attemptsDir = job.remote ? path.join(jobDir, "attempts") : undefined;
  const captures = new Map<string, string>();
  function remember(dir: string | undefined) {
    if (!dir || !path.isAbsolute(dir)) return;
    const resolved = path.resolve(dir);
    if (attemptsDir) {
      const relative = path.relative(attemptsDir, resolved);
      if (!path.isAbsolute(relative) && relative !== ".." && !relative.startsWith(`..${path.sep}`)) return;
    }
    captures.set(process.platform === "win32" ? resolved.toLowerCase() : resolved, resolved);
  }

  try {
    for (const row of job.results ?? []) remember(row.run_dir);
    for (const row of job.progress?.cases ?? []) remember(row.run_dir);

    const log = await readIfPresent(path.join(jobDir, "run.log"));
    for (const filename of recordedSummaryPaths(job.summaryPath, log)) {
      if (!path.isAbsolute(filename)) continue;
      const text = await readIfPresent(filename);
      if (!text) continue;
      const summary = JSON.parse(text) as BatchRecord;
      if (!batchBelongsToJob(filename, job.summaryPath, summary.excel, jobDir)) continue;
      for (const row of summary.results ?? []) remember(row.run_dir);
    }

    return attemptsDir ? [attemptsDir, ...captures.values()] : [...captures.values()];
  } catch (error) {
    console.warn("无法统计任务媒体大小", job.id, error);
    return null;
  }
}

export async function readJobsMediaBytes(jobs: JobMeta[]) {
  const entries = await Promise.all(jobs.map(async (job) => [job.id, await recordedCaptureDirs(job)] as const));
  return runPythonModule("echo_eval.runner.media_sizes", "媒体占用统计", {
    body: Object.fromEntries(entries),
    timeoutMs: 30_000,
  });
}
