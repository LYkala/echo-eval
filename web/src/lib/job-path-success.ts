import path from "node:path";
import { getJobCaseStatus, getManualCaseVerdict } from "./job-case-status";
import type { JobPathLatency } from "./job-path-latency";
import { resolveJobDataset, type JobMeta } from "./jobs";
import { repoRoot } from "./paths";
import { runPythonModule } from "./python-settings";

export type JobPathSuccess = Record<"overall" | keyof JobPathLatency, {
  passed: number;
  count: number;
}>;

function prepareJob(job: JobMeta) {
  const results = new Map((job.results ?? []).map((row) => [row.case_id, row]));
  const progress = new Map((job.progress?.cases ?? []).map((row) => [row.case_id, row]));
  const cases = [];
  for (const caseId of new Set([...results.keys(), ...progress.keys()])) {
    const result = results.get(caseId);
    const current = progress.get(caseId);
    const manualVerdict = getManualCaseVerdict(job, caseId);
    const status = getJobCaseStatus(result, current, job.status, manualVerdict);
    if (status !== "passed" && status !== "failed" && status !== "error") continue;

    // A recorded attempt without a capture must not reuse a previous judgment.
    const runDir = current?.run_dir || (current?.path_labels === undefined ? result?.run_dir : undefined);
    cases.push({ case_id: caseId, status, manual_verdict: manualVerdict, run_dir: runDir });
  }

  let source: string | undefined;
  if (cases.length && !job.demo) {
    try {
      source = resolveJobDataset(job);
    } catch {
      // Historical jobs can still use the copy of each case saved with its results.
    }
  }
  return { source, cases };
}

export async function readJobsPathSuccess(jobs: JobMeta[]) {
  return runPythonModule("echo_eval.runner.path_success", "路径成功率统计", {
    args: [path.join(repoRoot(), "artifacts")],
    body: Object.fromEntries(jobs.map((job) => [job.id, prepareJob(job)])),
    timeoutMs: 30_000,
  });
}
