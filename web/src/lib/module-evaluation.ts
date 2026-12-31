import { getJobCaseStatus, getManualCaseVerdict, type JobCaseStatus } from "./job-case-status";
import { getCaseDetail, readJob, type JobMeta } from "./jobs";
import { moduleStatusMatches, type ModuleResultFilter } from "./module-result-filter";
import type { ModuleElement, ModuleScan } from "./module-scan-store";

export const MODULE_PAGE_SIZE = 20;

export function readModuleJob(scan: Pick<ModuleScan, "id" | "jobId" | "datasetId">) {
  if (!scan.jobId) return null;
  const job = readJob(scan.jobId, { includeMetrics: false });
  return job?.moduleRealtime && job.datasetId === (scan.datasetId ?? scan.id) ? job : null;
}

export function moduleCaseRows(scan: ModuleScan, job: JobMeta) {
  const results = new Map(job.results.map((row) => [row.case_id, row]));
  const progress = new Map(job.progress?.cases.map((row) => [row.case_id, row]));
  type CaseRow = { id: string; status: JobCaseStatus; phase?: string; error?: string; evidence: boolean };
  const rows = new Map<string, CaseRow>();
  for (const { caseId: id, risk } of scan.elements ?? []) {
    if (!id || risk) continue;
    const result = results.get(id);
    const current = progress.get(id);
    const status = getJobCaseStatus(result, current, job.status, getManualCaseVerdict(job, id));
    rows.set(id, {
      id, status, phase: current?.device_label ?? current?.phase_label,
      error: current?.error || result?.error || result?.judge_skip_reason,
      evidence: Boolean(current?.run_dir || result?.run_dir),
    });
  }
  return rows;
}

export function moduleElementPage(
  elements: ModuleElement[], rows: ReturnType<typeof moduleCaseRows>, filter: ModuleResultFilter, requestedPage: number,
) {
  const matching = filter === "all" ? elements : elements.filter(({ caseId }) => {
    const row = caseId && rows.get(caseId);
    return row && moduleStatusMatches(row.status, filter);
  });
  const totalPages = Math.max(1, Math.ceil(matching.length / MODULE_PAGE_SIZE));
  const page = Number.isSafeInteger(requestedPage) ? Math.min(Math.max(requestedPage, 1), totalPages) : 1;
  const offset = (page - 1) * MODULE_PAGE_SIZE;
  const visible = matching.slice(offset, offset + MODULE_PAGE_SIZE);
  return { page, totalPages, filteredElementCount: matching.length, elements: visible };
}

export function moduleEvaluation(
  scan: ModuleScan, job: JobMeta, caseRows: ReturnType<typeof moduleCaseRows>, elements: ModuleElement[],
) {
  const counts: Record<JobCaseStatus, number> = { passed: 0, failed: 0, error: 0, skipped: 0, cancelled: 0, pending: 0, running: 0 };
  for (const { status } of caseRows.values()) counts[status]++;
  const rows = elements.flatMap(({ caseId }) => {
    const row = caseId && caseRows.get(caseId);
    return row ? [row] : [];
  });
  const total = scan.executable ?? Object.values(counts).reduce((sum, value) => sum + value, 0);
  const done = counts.passed + counts.failed + counts.error + counts.skipped + counts.cancelled;
  const active = job.status === "scheduled" || job.status === "queued" || job.status === "running";
  return {
    status: job.status, active, stopping: job.remote?.command === "stop", recoveryState: job.recoveryState,
    startedAt: job.startedAt, finishedAt: job.finishedAt, attempt: job.remote?.attempt, total, done, counts, rows,
    currentCase: job.progress?.current_name,
    phase: job.progress?.phase_label, error: job.error,
  };
}

export function moduleCaseEvidence(job: JobMeta, caseId: string) {
  const detail = getCaseDetail(job.id, caseId, job);
  if (!detail) return null;
  const timeline = detail.timeline as {
    actual_title?: string;
    frames?: Array<{ second: number; file: string }>;
    attempts?: Array<{ number: number; status: JobCaseStatus; reason?: string; actual_title?: string; dispatched?: boolean }>;
    return?: { status: string; error?: string; before_back?: { file?: string; reason?: string };
      attempts?: Array<{ number: number; file?: string; returned?: boolean; reason?: string }> };
  } | null;
  const verdict = (detail.evaluation as { result_parsed?: Array<{ reason?: string }> } | null)?.result_parsed?.[0];
  const labels = new Map<string, string>([["00-before.png", "下发前"]]);
  for (const frame of timeline?.frames ?? []) labels.set(frame.file, `点击后第 ${frame.second} 秒`);
  const beforeBack = timeline?.return?.before_back?.file;
  if (beforeBack) labels.set(beforeBack, "返回前核验");
  for (const attempt of timeline?.return?.attempts ?? []) {
    if (attempt.file) labels.set(attempt.file, `第 ${attempt.number} 次返回核验`);
  }
  const mediaUrl = (url: string) => `${url}&attempt=${job.remote?.attempt ?? 1}`;
  return {
    reason: verdict?.reason || detail.result.error, actualTitle: timeline?.actual_title, back: timeline?.return, attempts: timeline?.attempts,
    latency: detail.latency,
    utteranceLogs: Object.fromEntries(Object.entries(detail.utteranceLogs).map(([index, url]) => [index, mediaUrl(url)])),
    video: detail.video ? { ...detail.video, url: mediaUrl(detail.video.url) } : null,
    frames: detail.frames.map((url, index) => ({ url: mediaUrl(url), label: labels.get(url.split("/").pop() ?? "") ?? `评测截图 ${index + 1}` })),
  };
}
