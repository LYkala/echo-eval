import Link from "next/link";
import { notFound } from "next/navigation";
import { readJob } from "@/lib/jobs";
import { loadJobPathLabels } from "@/lib/job-case-metadata";
import { getJobCaseStatus, type JobCaseStatus } from "@/lib/job-case-status";
import { aggregateJobMetrics } from "@/lib/metrics-aggregate";
import { caseListHref, caseListSearch, categoryLabels, pageSizes, parseCaseListQuery, resultLabels, type CaseListQuery } from "@/lib/run-case-list-query";
import { buttonVariants } from "@/components/ui/button";
import { RunCaseRow } from "@/components/run-case-row";
import { RunExportButton } from "@/components/run-export-button";
import { RunRerunControls } from "@/components/run-rerun-controls";
import { RunStatusBadge, RunTaskControls } from "@/components/run-task-controls";

export const dynamic = "force-dynamic";

function countResults(cases: { status: JobCaseStatus }[]) {
  const counts = new Map<string, number>([["all", cases.length]]);
  for (const row of cases) counts.set(row.status, (counts.get(row.status) || 0) + 1);
  return counts;
}

export default async function RunDetailPage({ params, searchParams }: {
  params: Promise<{ id: string }>;
  searchParams: Promise<CaseListQuery>;
}) {
  const [{ id }, query] = await Promise.all([params, searchParams]);
  const job = readJob(id);
  if (!job) notFound();

  const { result: activeResult, category: activeCategory, pageSize, page: requestedPage } = parseCaseListQuery(query);
  const agg = aggregateJobMetrics(job.results || []);
  const progressCases = job.progress?.cases || [];
  const resultById = new Map((job.results || []).map((r) => [r.case_id, r]));
  const progressById = new Map(progressCases.map((c) => [c.case_id, c]));
  const running = ["queued", "running"].includes(job.status);
  // Finished or cancelled (not demo): allow per-case rerun regardless of pass/fail.
  const canRerunJob = !job.demo && !running;

  // Union progress + results so a single-case rerun (progress subset) does not
  // hide sibling history. Prefer results order when it already has siblings.
  const progressIdSet = new Set(progressCases.map((c) => c.case_id));
  const resultIds = (job.results || []).map((r) => r.case_id);
  const hasSiblingResults = resultIds.some((id) => !progressIdSet.has(id));
  const orderedIds: string[] = [];
  const seenIds = new Set<string>();
  const pushId = (id: string) => {
    if (!id || seenIds.has(id)) return;
    orderedIds.push(id);
    seenIds.add(id);
  };
  if (hasSiblingResults && resultIds.length) {
    for (const id of resultIds) pushId(id);
    for (const c of progressCases) pushId(c.case_id);
  } else if (progressCases.length) {
    for (const c of progressCases) pushId(c.case_id);
    for (const id of resultIds) pushId(id);
  } else {
    for (const id of resultIds) pushId(id);
  }

  const cases = orderedIds.map((caseId) => {
    const r = resultById.get(caseId);
    const c = progressById.get(caseId);
    return { caseId, r, c, status: getJobCaseStatus(r, c, job.status) };
  });
  const resultCounts = countResults(cases);
  let pathLabelsById = new Map<string, string[]>();
  let casesByCategory = cases;
  if (activeCategory !== "all") {
    const categoryLabel = categoryLabels.get(activeCategory) ?? "";
    pathLabelsById = await loadJobPathLabels(job);
    casesByCategory = cases.filter(({ caseId, c, r }) =>
      (c?.path_labels ?? r?.path_labels ?? pathLabelsById.get(caseId))?.includes(categoryLabel)
    );
  }
  const filterCounts = activeCategory === "all" ? resultCounts : countResults(casesByCategory);
  const filteredCases = activeResult === "all" ? casesByCategory : casesByCategory.filter((row) => row.status === activeResult);
  const listQuery = { result: activeResult, category: activeCategory, pageSize };
  const totalPages = Math.max(1, Math.ceil(filteredCases.length / pageSize));
  const page = Math.min(totalPages, requestedPage);
  const detailSearch = caseListSearch({ ...listQuery, page });
  const offset = (page - 1) * pageSize;
  const pageCases = filteredCases.slice(offset, offset + pageSize);
  const numberedPages = Array.from(new Set([1, page - 1, page, page + 1, totalPages]))
    .filter((number) => number >= 1 && number <= totalPages)
    .sort((a, b) => a - b);
  if (activeCategory === "all" && pageCases.some(({ c, r }) => c?.path_labels === undefined && r?.path_labels === undefined)) {
    pathLabelsById = await loadJobPathLabels(job);
  }

  const visibleRows = pageCases.map(({ caseId, r, c, status }) => {
    const stopped = job.status === "cancelled";
    const judgeBusy = ["pending", "queued", "running", "等待"].includes(c?.judge_status || c?.judge_label || "");
    const runDirMatches = (c?.run_dir || "") === (r?.run_dir || "");
    const currentResult = status === "pending" || (c?.path_labels !== undefined && !runDirMatches)
      ? undefined
      : r;
    return {
      case_id: caseId,
      name: c?.name || r?.name || caseId,
      error: c?.error || currentResult?.error,
      run_dir: c?.run_dir || currentResult?.run_dir,
      metrics: currentResult?.metrics,
      path_labels: c?.path_labels ?? r?.path_labels ?? pathLabelsById.get(caseId),
      started_at: c?.started_at || currentResult?.started_at,
      finished_at: c?.finished_at || currentResult?.finished_at,
      device_label: stopped && c?.device_status === "running" ? "已停止" : c?.device_label || c?.device_status,
      judge_label: stopped && judgeBusy ? "已停止" : c?.judge_label || c?.judge_status,
      status,
    };
  });

  return (
    <div className="animate-rise space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link href="/runs" className="text-sm text-muted-foreground hover:text-foreground">
            ← 历史任务
          </Link>
          <h1 className="mt-2 font-display text-3xl font-semibold">{job.id}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {job.datasetName} · backend={job.backend}
            {job.caseId ? ` · case=${job.caseId}` : " · 全表"}
            {job.status === "cancelled" ? " · 已停止（保留已完成用例）" : ""}
          </p>
        </div>
        <div className="flex flex-col items-end gap-2">
          <RunStatusBadge status={job.status} completed={job.completed} pauseState={job.pauseState} />
          {running && !job.demo && (
            <RunTaskControls
              job={{ id: job.id, pauseState: job.pauseState, pauseSupported: job.pauseSupported }}
              phase={job.progress?.phase}
            />
          )}
          {canRerunJob ? (
            <div className="flex flex-wrap items-start justify-end gap-2">
              <RunRerunControls jobId={job.id} />
              <RunExportButton jobId={job.id} />
            </div>
          ) : null}
        </div>
      </div>

      <div className="grid grid-cols-3 gap-3 text-center">
        <div className="rounded-lg border bg-card/80 px-3 py-4">
          <div className="text-xs text-muted-foreground">GUI 通过</div>
          <div className="text-2xl font-semibold">{resultCounts.get("passed") ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-card/80 px-3 py-4">
          <div className="text-xs text-muted-foreground">GUI 失败</div>
          <div className="text-2xl font-semibold">{resultCounts.get("failed") ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-card/80 px-3 py-4">
          <div className="text-xs text-muted-foreground">错误</div>
          <div className="text-2xl font-semibold">{resultCounts.get("error") ?? 0}</div>
        </div>
      </div>

      {agg.asr_n || agg.latency_n || agg.mos_n ? (
        <div className="grid gap-3 text-center sm:grid-cols-3">
          <div className="rounded-lg border bg-card/80 px-3 py-4">
            <div className="text-xs text-muted-foreground">
              ASR 准确率（均）{agg.asr_n ? ` · n=${agg.asr_n}` : ""}
            </div>
            <div className="text-2xl font-semibold">
              {agg.asr_mean != null ? `${(agg.asr_mean * 100).toFixed(0)}%` : "—"}
            </div>
          </div>
          <div className="rounded-lg border bg-card/80 px-3 py-4">
            <div className="text-xs text-muted-foreground">
              时延均值{agg.latency_n ? ` · n=${agg.latency_n}` : ""}
            </div>
            <div className="text-2xl font-semibold">
              {agg.latency_mean_sec != null ? `${agg.latency_mean_sec.toFixed(3)}s` : "—"}
            </div>
          </div>
          <div className="rounded-lg border bg-card/80 px-3 py-4">
            <div className="text-xs text-muted-foreground">
              MOS 均值{agg.mos_n ? ` · n=${agg.mos_n}` : ""}
            </div>
            <div className="text-2xl font-semibold">
              {agg.mos_mean != null ? agg.mos_mean.toFixed(1) : "—"}
            </div>
          </div>
        </div>
      ) : null}

      {job.remote && job.note ? <p role="status" className="text-sm text-muted-foreground">{job.note}</p> : null}
      {!job.completed && job.error ? <p className="text-sm text-rose-700">{job.error}</p> : null}

      {cases.length ? (
        <div id="case-results" className="scroll-mt-4 space-y-3">
          <nav className="flex flex-wrap items-center gap-2" aria-label="按执行结果筛选">
            {Array.from(resultLabels, ([result, label]) => (
              <Link
                key={result}
                href={caseListHref(job.id, { ...listQuery, result })}
                prefetch={false}
                scroll={false}
                aria-current={activeResult === result ? "page" : undefined}
                className={buttonVariants({ size: "sm", variant: activeResult === result ? "default" : "outline" })}
              >
                {label} <span className="tabular-nums opacity-80">{filterCounts.get(result) || 0}</span>
              </Link>
            ))}
          </nav>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <nav className="flex flex-wrap items-center gap-1.5" aria-label="按用例分类筛选">
              {Array.from(categoryLabels, ([category, label]) => (
                <Link
                  key={category}
                  href={caseListHref(job.id, { ...listQuery, category })}
                  prefetch={false}
                  scroll={false}
                  aria-current={activeCategory === category ? "true" : undefined}
                  className={buttonVariants({ size: "sm", variant: activeCategory === category ? "default" : "outline" })}
                >
                  {label}
                </Link>
              ))}
            </nav>
            <nav className="flex flex-wrap items-center gap-1.5" aria-label="每页条数">
              <span className="mr-1 text-sm text-muted-foreground">每页</span>
              {pageSizes.map((size) => (
                <Link
                  key={size}
                  href={caseListHref(job.id, { ...listQuery, pageSize: size })}
                  prefetch={false}
                  scroll={false}
                  aria-label={`每页 ${size} 条`}
                  aria-current={size === pageSize ? "true" : undefined}
                  className={buttonVariants({ size: "sm", variant: size === pageSize ? "default" : "outline" })}
                >
                  {size} 条
                </Link>
              ))}
            </nav>
          </div>
          <p className="text-sm tabular-nums text-muted-foreground">
            {visibleRows.length
              ? `第 ${offset + 1}–${offset + visibleRows.length} 条，共 ${filteredCases.length} 条`
              : "当前筛选没有匹配的用例。"}
          </p>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">暂无用例记录。</p>
      )}

      {visibleRows.length ? (
        <>
          <ul className="space-y-2" aria-label="用例列表">
            {visibleRows.map((row) => (
              <RunCaseRow
                key={row.case_id}
                jobId={job.id}
                row={row}
                detailSearch={detailSearch}
                canRerun={canRerunJob}
                statusLabel={resultLabels.get(row.status) || row.status}
              />
            ))}
          </ul>
          {totalPages > 1 ? (
            <nav className="flex flex-wrap items-center justify-end gap-2" aria-label="用例分页">
              {page > 1 ? (
                <Link href={`${caseListHref(job.id, { ...listQuery, page: page - 1 })}#case-results`} prefetch={false}
                  className={buttonVariants({ size: "sm", variant: "outline" })}>上一页</Link>
              ) : (
                <span className={buttonVariants({ size: "sm", variant: "outline", className: "opacity-50" })}
                  aria-disabled="true">上一页</span>
              )}
              {numberedPages.map((number, index) => (
                <span key={number} className="flex items-center gap-2">
                  {index > 0 && number - numberedPages[index - 1] > 1 ? <span aria-hidden="true">…</span> : null}
                  {number === page ? (
                    <span aria-current="page" aria-label={`第 ${number} 页`}
                      className={buttonVariants({ size: "sm", variant: "default" })}>{number}</span>
                  ) : (
                    <Link href={`${caseListHref(job.id, { ...listQuery, page: number })}#case-results`} prefetch={false}
                      aria-label={`第 ${number} 页`}
                      className={buttonVariants({ size: "sm", variant: "outline" })}>{number}</Link>
                  )}
                </span>
              ))}
              {page < totalPages ? (
                <Link href={`${caseListHref(job.id, { ...listQuery, page: page + 1 })}#case-results`} prefetch={false}
                  className={buttonVariants({ size: "sm", variant: "outline" })}>下一页</Link>
              ) : (
                <span className={buttonVariants({ size: "sm", variant: "outline", className: "opacity-50" })}
                  aria-disabled="true">下一页</span>
              )}
            </nav>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
