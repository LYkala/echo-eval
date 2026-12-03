import Link from "next/link";
import { CaseActualPaths, CaseExecutionError, CaseExecutionTimes, CasePathLabels } from "@/components/case-execution-details";
import { MetricsChips } from "@/components/case-metrics";
import { RunRerunControls } from "@/components/run-rerun-controls";
import { Badge } from "@/components/ui/badge";
import type { JobCaseStatus } from "@/lib/job-case-status";
import type { CaseMetricsBrief } from "@/lib/jobs";

type RunCaseRowData = {
  case_id: string;
  name: string;
  error?: string;
  run_dir?: string;
  metrics?: CaseMetricsBrief;
  path_labels?: string[];
  started_at?: string;
  finished_at?: string;
  device_label?: string;
  judge_label?: string;
  status: JobCaseStatus;
};

export function RunCaseRow({ jobId, row, detailSearch, canRerun, statusLabel }: {
  jobId: string;
  row: RunCaseRowData;
  detailSearch: string;
  canRerun: boolean;
  statusLabel: string;
}) {
  const title = (
    <span className="flex flex-wrap items-baseline gap-x-2 [overflow-wrap:anywhere]">
      <span className="font-medium">{row.case_id}</span>
      <span className="text-muted-foreground">{row.name}</span>
    </span>
  );
  const badgeVariant = row.status === "passed" ? "pass"
    : row.status === "failed" || row.status === "error" ? "fail"
    : row.status === "running" ? "running" : "secondary";
  const badgeLabel = row.status === "passed" ? "GUI PASS" : row.status === "failed" ? "GUI FAIL" : statusLabel;

  return (
    <li className="rounded-lg border bg-card/80 px-4 py-3">
      <div className="grid items-start gap-x-5 gap-y-3 text-sm sm:grid-cols-2 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)_minmax(0,1.15fr)_auto]">
        <div className="min-w-0 space-y-1.5">
          {row.run_dir ? (
            <Link
              href={`/runs/${encodeURIComponent(jobId)}/cases/${encodeURIComponent(row.case_id)}${detailSearch}`}
              prefetch={false}
              className="inline-block max-w-full hover:underline"
            >
              {title}
            </Link>
          ) : title}
          <CasePathLabels pathLabels={row.path_labels} />
          {row.metrics?.actual_paths ? (
            <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <span>实测</span><CaseActualPaths paths={row.metrics.actual_paths} />
            </div>
          ) : null}
        </div>

        <div className="min-w-0">
          <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs" aria-label="设备与评判进度">
            <dt className="text-muted-foreground">设备</dt>
            <dd className="[overflow-wrap:anywhere]">{row.device_label || "—"}</dd>
            <dt className="text-muted-foreground">GUI</dt>
            <dd className="[overflow-wrap:anywhere]">{row.judge_label || "—"}</dd>
          </dl>
          {row.metrics ? <div className="mt-1.5"><MetricsChips metrics={row.metrics} /></div> : null}
        </div>

        <CaseExecutionTimes startedAt={row.started_at} finishedAt={row.finished_at} />

        <div className="flex flex-wrap items-start gap-2 sm:justify-end lg:flex-col lg:items-end">
          <Badge variant={badgeVariant}>{badgeLabel}</Badge>
          {canRerun ? <RunRerunControls jobId={jobId} caseId={row.case_id} label="重跑本条" /> : null}
        </div>
      </div>
      {row.status === "error" ? <CaseExecutionError reason={row.error} /> : null}
    </li>
  );
}
