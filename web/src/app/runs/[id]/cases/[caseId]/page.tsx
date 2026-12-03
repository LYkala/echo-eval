import Link from "next/link";
import { notFound } from "next/navigation";
import { getCaseDetail } from "@/lib/jobs";
import { loadJobPathLabels } from "@/lib/job-case-metadata";
import { getJobCaseStatus } from "@/lib/job-case-status";
import { caseListHref, parseCaseListQuery, type CaseListQuery } from "@/lib/run-case-list-query";
import { Badge } from "@/components/ui/badge";
import { CaseExecutionError, CaseExecutionTimes, CasePathLabels } from "@/components/case-execution-details";
import { CaseMedia } from "@/components/case-media";
import { CaseMetricsPanels } from "@/components/case-metrics";

export const dynamic = "force-dynamic";

export default async function CaseDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string; caseId: string }>;
  searchParams: Promise<CaseListQuery>;
}) {
  const [{ id, caseId }, query] = await Promise.all([params, searchParams]);
  const detail = getCaseDetail(id, decodeURIComponent(caseId));
  if (!detail) notFound();
  const returnHref = `${caseListHref(id, parseCaseListQuery(query))}#case-results`;
  const progress = detail.job.progress?.cases.find((row) => row.case_id === detail.result.case_id);
  const status = getJobCaseStatus(detail.result, progress, detail.job.status);
  const pathLabels = progress?.path_labels ?? detail.result.path_labels
    ?? (await loadJobPathLabels(detail.job)).get(detail.result.case_id);

  const steps =
    (detail.caseJson as { steps?: { text: string; wait_sec: number }[] } | null)?.steps || [];
  const textMode = (detail.caseJson as { input_mode?: string } | null)?.input_mode === "text";
  const expected =
    (detail.caseJson as { expected?: string } | null)?.expected ||
    ((detail.evaluation as { result_parsed?: unknown }) ? "" : "");
  const parsed =
    (
      detail.evaluation as {
        result_parsed?: { expectation?: string; result?: string; reason?: string }[];
        mode?: string;
      } | null
    )?.result_parsed || [];
  const mode = (detail.evaluation as { mode?: string } | null)?.mode;
  const badgeLabel = mode === "adb_system_settings" ? "ADB" : mode === "adb_and_gui" ? "ADB / GUI" : "GUI";

  return (
    <div className="animate-rise space-y-8">
      <header className="space-y-3">
        <Link href={returnHref} className="text-sm text-muted-foreground hover:text-foreground">
          ← 返回任务
        </Link>
        <div className="grid items-start gap-x-6 gap-y-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,1.45fr)_minmax(0,0.9fr)_minmax(0,1fr)_auto] lg:items-center">
          <div className="min-w-0 [overflow-wrap:anywhere]">
            <h1 className="font-display text-3xl font-semibold">{detail.result.case_id}</h1>
            <p className="mt-1 text-sm text-muted-foreground">{detail.result.name}</p>
          </div>
          <div className="min-w-0 space-y-1.5">
            <p className="text-xs text-muted-foreground">用例分类</p>
            {pathLabels?.length ? <CasePathLabels pathLabels={pathLabels} /> : <p className="text-sm">—</p>}
          </div>
          <CaseExecutionTimes
            startedAt={progress?.started_at || detail.result.started_at}
            finishedAt={progress?.finished_at || detail.result.finished_at}
          />
          <div className="justify-self-start sm:justify-self-end">
            {status === "passed" ? (
              <Badge variant="pass">{badgeLabel} PASS</Badge>
            ) : status === "failed" ? (
              <Badge variant="fail">{badgeLabel} FAIL</Badge>
            ) : status === "error" ? (
              <Badge variant="fail">错误</Badge>
            ) : (
              <Badge variant="secondary">—</Badge>
            )}
          </div>
        </div>
      </header>

      {status === "error" ? <CaseExecutionError reason={progress?.error || detail.result.error} /> : null}
      {detail.result.evidence_warning ? <p role="status" className="text-sm text-muted-foreground">{detail.result.evidence_warning}</p> : null}

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">
          {textMode ? "测试步骤 / ADB 文字指令" : "测试步骤 / 音频"}
        </h2>
        <ol className="space-y-2 text-sm">
          {steps.map((s, i) => (
            <li key={i} className="rounded-md border bg-card/70 px-3 py-2">
              <span className="font-medium">
                {i + 1}. {s.text}
              </span>
              <span className="ml-2 text-muted-foreground">wait {s.wait_sec}s</span>
            </li>
          ))}
        </ol>
        {detail.job.mediaPurged && !detail.video && !(detail.frames || []).length ? (
          <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
            该任务媒体已瘦身清理（录屏/截帧/步骤音频已删除），评判文字结果仍保留。可在「任务管理」查看清理状态。
          </p>
        ) : (
          <CaseMedia audios={detail.audios} frames={detail.frames} video={detail.video} />
        )}
      </section>

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">预期结果</h2>
        <pre className="whitespace-pre-wrap rounded-md border bg-card/70 p-3 text-sm">
          {expected ||
            (detail.caseJson as { exceptions?: string[] } | null)?.exceptions?.join("\n") ||
            "—"}
        </pre>
      </section>

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">{badgeLabel} 评判</h2>
        <ul className="space-y-2">
          {parsed.length ? (
            parsed.map((p, i) => (
              <li key={i} className="rounded-md border bg-card/70 px-3 py-2 text-sm">
                <div className="font-medium">
                  {p.expectation || "预期结果"} · {p.result === "needs_review" ? "需复核" : p.result}
                </div>
                <div className="break-all text-muted-foreground">{p.reason}</div>
              </li>
            ))
          ) : (
            <li className="text-sm text-muted-foreground">无解析结果</li>
          )}
        </ul>
      </section>

      <CaseMetricsPanels
        asr={detail.asr as never}
        latency={detail.latency as never}
        mos={detail.mos as never}
        asrFrames={detail.asrFrames}
        mosAudios={detail.mosAudios}
      />

      {detail.report ? (
        <section className="space-y-3">
          <h2 className="font-display text-xl font-semibold">报告</h2>
          <pre className="whitespace-pre-wrap rounded-md border bg-card/70 p-3 text-sm">
            {detail.report}
          </pre>
        </section>
      ) : null}
    </div>
  );
}
