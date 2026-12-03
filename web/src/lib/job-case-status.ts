import type { JobCaseResult, JobProgressCase, JobStatus } from "./jobs";

export type JobCaseStatus = "passed" | "failed" | "error" | "skipped" | "cancelled" | "pending" | "running";

export function getJobCaseStatus(
  result?: JobCaseResult,
  progress?: JobProgressCase,
  jobStatus?: JobStatus,
): JobCaseStatus {
  const status = progress?.status;
  if (status === "skipped" || progress?.device_status === "skipped") return "skipped";
  if (status === "passed" || status === "failed" || status === "error") return status;
  if (status === "cancelled") {
    return progress?.started_at || progress?.run_dir || result?.run_dir ? "cancelled" : "pending";
  }

  const active = jobStatus === "queued" || jobStatus === "running";
  if (active && (status === "pending" || status === "queued")) return "pending";
  if (active && status === "running") return "running";
  if (result?.passed === true) return "passed";
  if (result?.passed === false) return "failed";
  if (result?.error) return "error";

  const started = progress?.started_at || progress?.run_dir || result?.run_dir || status === "running";
  if (started && jobStatus === "cancelled") return "cancelled";
  if (started && jobStatus === "error") return "error";
  return status === "running" ? "running" : "pending";
}
