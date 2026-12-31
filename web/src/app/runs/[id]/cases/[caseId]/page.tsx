import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowLeft, Camera, ClipboardCheck, FileText, ListChecks, Target } from "lucide-react";
import { formatBeijingLog } from "@/lib/beijing-time";
import { readJob } from "@/lib/jobs";
import { readReviewedCaseDetail } from "@/lib/job-case-review";
import { loadJobPathLabels, loadJobUtterancePathLabels } from "@/lib/job-case-metadata";
import { caseListHref, parseCaseListQuery, type CaseListQuery } from "@/lib/run-case-list-query";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { CaseExecutionError, CaseExecutionTimes, CasePathBadge, CasePathLabels, UtteranceVerdictBadge } from "@/components/case-execution-details";
import { CaseMedia } from "@/components/case-media";
import { CloudVoiceCaseResults } from "@/components/cloud-voice-results";
import { VoiceCaseRefresh } from "@/components/voice-case-refresh";
import { CaseMetricsPanels } from "@/components/case-metrics";
import { CaseVerdictControl } from "@/components/case-verdict-control";
import { PageHeading } from "@/components/page-heading";
import { RunAutoRefresh } from "@/components/run-task-controls";

export const dynamic = "force-dynamic";

export default async function CaseDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string; caseId: string }>;
  searchParams: Promise<CaseListQuery>;
}) {
  const [{ id, caseId }, query] = await Promise.all([params, searchParams]);
  const job = readJob(id);
  if (!job) notFound();
  const returnHref = `${caseListHref(id, parseCaseListQuery(query))}#case-results`;
  if (job.taskType === "dialogue-voice") {
    if (!job.results.some(r => r.case_id === caseId) && !job.progress?.cases?.some(r => r.case_id === caseId)) notFound();
    return <div className="animate-rise space-y-6" data-dialogue-view>
      <PageHeading icon={ClipboardCheck} title={`主对话 · 用例 ${caseId}`} description={job.datasetName}>
        <Link href={returnHref} className="inline-flex items-center gap-2 text-sm font-medium text-muted-foreground hover:text-primary">
          <ArrowLeft className="size-4" aria-hidden/>返回用例列表
        </Link>
      </PageHeading>
      {["queued", "running"].includes(job.status) && <VoiceCaseRefresh/>}
      <CloudVoiceCaseResults job={job} caseId={caseId} />
    </div>;
  }
  const detail = await readReviewedCaseDetail(id, caseId, job);
  if (!detail) notFound();
  const progress = detail.job.progress?.cases.find((row) => row.case_id === detail.result.case_id);
  const { automaticStatus, manualVerdict, manualUtteranceVerdicts, utteranceVerdicts } = detail;
  const status = manualVerdict ?? automaticStatus;
  const active = detail.job.status === "queued" || detail.job.status === "running";
  const canMark = !detail.job.demo && !active && detail.job.status !== "scheduled" && !detail.job.remote?.forceStopPending;
  const manualSteps = utteranceVerdicts.map((_, i) => Boolean(manualVerdict || manualUtteranceVerdicts?.[i + 1]));
  const pathLabels = progress?.path_labels ?? detail.result.path_labels
    ?? (await loadJobPathLabels(detail.job)).get(detail.result.case_id);

  const storedCase = detail.caseJson as {
    steps?: { text: string; wait_sec?: number }[];
    rounds?: { utterances: string[]; category?: string | null }[];
    input_mode?: string;
    expected?: string;
    exceptions?: string[];
    module_view?: { format?: string; target?: string };
  } | null;
  const steps = storedCase?.steps || [];
  const textMode = storedCase?.input_mode === "text";
  const utterancePaths = textMode
    ? await loadJobUtterancePathLabels(detail.job, detail.result.case_id, steps.map((step) => step.text), storedCase?.rounds)
    : [];
  const expected = storedCase?.expected || storedCase?.exceptions?.join("\n");
  const evaluation = detail.evaluation as {
    result_parsed?: { expectation?: string; result?: string; reason?: string }[];
    mode?: string;
    backend?: string;
    images?: string[];
  } | null;
  const parsed = Array.isArray(evaluation?.result_parsed) ? evaluation.result_parsed : [];
  const original = (detail.originalEvaluation as typeof evaluation)?.result_parsed;
  const mode = evaluation?.mode;
  const badgeLabel = mode === "adb_system_settings" ? "ADB" : mode === "adb_and_gui" ? "ADB / GUI" : "GUI";
  const moduleTimeline = detail.timeline?.mode === "module_realtime" ? detail.timeline as {
    frames: { second: number; file: string | null; requested_ms?: number; video_offset_sec?: number }[];
    actual_title?: string;
    navigation?: { utterance: string; file?: string }[];
    return?: { status: string; error?: string; attempts?: { number: number; returned: boolean; file?: string; reason?: string }[] };
  } : null;
  const moduleFrameLabels = moduleTimeline ? Object.fromEntries([
    ["00-before.png", "点击前"], ["99-return.png", "返回指令后"],
    ...moduleTimeline.frames.flatMap(({ second, file, requested_ms, video_offset_sec }) => file
      ? [[file, `点击后第 ${second} 秒${video_offset_sec != null ? `（录屏 ${video_offset_sec.toFixed(2)} 秒处）` :
          requested_ms != null ? `（${(requested_ms / 1000).toFixed(2)} 秒发起截图）` : ""}`]] : []),
    ...(moduleTimeline.navigation ?? []).flatMap(({ utterance, file }) => file
      ? [[file, file === "00-before.png" ? `${utterance}后找到用例` : `${utterance}后`]] : []),
    ...(moduleTimeline.return?.attempts ?? []).flatMap(({ number, file, returned }) => file
      ? [[file, `第 ${number} 次返回 · ${returned ? "已确认" : "未确认"}`]] : []),
  ]) : undefined;
  const moduleVerifyFrames = moduleTimeline?.return?.attempts?.flatMap(({ file, reason }) => file && reason ? [file] : []);

  return (
    <div className="animate-rise space-y-6">
      <RunAutoRefresh enabled={(active || !!detail.result.asrReview?.pending) && !detail.job.demo} />
      <PageHeading
        icon={ClipboardCheck}
        title={detail.result.case_id}
        description={detail.result.name !== detail.result.case_id ? detail.result.name : undefined}
        actions={
          <>
            {status === "passed" ? (
              <Badge variant="pass">{manualVerdict ? "手工通过" : `${badgeLabel} PASS`}</Badge>
            ) : status === "failed" ? (
              <Badge variant="fail">{manualVerdict ? "手工失败" : `${badgeLabel} FAIL`}</Badge>
            ) : status === "error" ? (
              <Badge variant="fail">错误</Badge>
            ) : (
              <Badge variant="secondary">—</Badge>
            )}
            {canMark ? <CaseVerdictControl jobId={id} caseId={detail.result.case_id} verdict={manualVerdict} /> : null}
          </>
        }
      >
        <Link href={returnHref} className="inline-flex items-center gap-2 text-sm font-medium text-muted-foreground hover:text-primary">
          <ArrowLeft className="size-4" aria-hidden="true" /> 返回任务
        </Link>
      </PageHeading>

      <Card className="grid items-start gap-4 px-4 py-4 sm:grid-cols-2 sm:px-5">
        <div className="min-w-0 space-y-1.5">
          <p className="text-xs font-medium text-muted-foreground">用例分类</p>
          {pathLabels?.length ? <CasePathLabels pathLabels={pathLabels} /> : <p className="text-sm">—</p>}
        </div>
        <CaseExecutionTimes
          startedAt={progress?.started_at || detail.result.started_at}
          finishedAt={progress?.finished_at || detail.result.finished_at}
        />
      </Card>

      {automaticStatus === "error" && <CaseExecutionError reason={progress?.error || detail.result.error} original={!!manualVerdict} />}
      {detail.result.evidence_warning ? <p role="status" className="text-sm text-muted-foreground">{detail.result.evidence_warning}</p> : null}

      <Card>
        <h2 className="flex items-center gap-2 px-5 pb-3 pt-5 text-base font-semibold"><Camera className="size-4 text-primary" aria-hidden="true" />执行证据</h2>
        <CardContent>
          {moduleTimeline && <div className="mb-4 flex flex-wrap gap-x-5 gap-y-2 text-sm">
            {storedCase?.module_view?.format === "video" && <>
              <span>目标视频 {storedCase.module_view.target || "—"}</span>
              <span>实际播放 {moduleTimeline.actual_title || "未确认"}</span>
            </>}
            {moduleTimeline.return?.status === "returned" && <span>已返回上一级</span>}
            {moduleTimeline.return?.status === "unconfirmed" && <span>未确认返回，已停止执行后续用例</span>}
            {moduleTimeline.return?.status === "restore_next_case" && <span>下一条用例执行前重新定位</span>}
            {!!moduleTimeline.navigation?.length && <span>查找用例滑动 {moduleTimeline.navigation.length} 次</span>}
          </div>}
          {!!moduleTimeline?.return?.attempts?.length && <ol className="mb-4 space-y-1 text-sm text-muted-foreground">
            {moduleTimeline.return.attempts.map(({ number, returned, reason }) => <li key={number}>
              第 {number} 次返回 · {returned ? "已确认" : "未确认"}{reason ? ` · ${reason}` : ""}
            </li>)}
          </ol>}
          {detail.job.mediaPurged && !detail.video && !(detail.frames || []).length ? (
            <p className="rounded-lg border bg-muted px-4 py-3 text-sm text-muted-foreground">
              已清理录屏、截帧和步骤音频。评判文字结果仍可查看。
            </p>
          ) : (
            <CaseMedia audios={detail.audios} frames={detail.frames} video={detail.video}
              frameLabels={moduleFrameLabels}
              modelFrames={evaluation?.backend === "vl" && Array.isArray(evaluation.images)
                ? [...new Set([...evaluation.images, ...(moduleVerifyFrames ?? [])])] : moduleVerifyFrames} />
          )}
        </CardContent>
      </Card>

      <div className="grid min-w-0 gap-4 lg:grid-cols-2">
        <Card>
          <h2 className="flex items-center gap-2 px-5 pb-3 pt-5 text-base font-semibold"><ListChecks className="size-4 text-primary" aria-hidden="true" />{textMode ? "ADB 文字指令" : "测试步骤"}</h2>
          <CardContent>
            {steps.length ? (
              <ol className="divide-y rounded-lg border bg-muted/40 text-sm">
                {steps.map((s, i) => (
                  <li key={i} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2.5">
                    <span className="min-w-0 flex-1 font-medium [overflow-wrap:anywhere]">{i + 1}. {s.text}</span>
                    <UtteranceVerdictBadge verdict={utteranceVerdicts[i]} manual={manualSteps[i]} />
                    {canMark && s.text?.trim() && (
                      <CaseVerdictControl jobId={id} caseId={detail.result.case_id}
                        verdict={manualUtteranceVerdicts?.[i + 1]}
                        utterance={{ index: i + 1, captureKey: detail.captureKey, inherits: !!manualVerdict }} />
                    )}
                    {textMode ? (
                      <div className="shrink-0" title="评测集标注的路径">
                        <span className="sr-only">语料分类 </span>
                        {utterancePaths[i] ? <CasePathBadge label={utterancePaths[i]} /> : <span className="text-xs text-muted-foreground">未标注</span>}
                      </div>
                    ) : null}
                    {s.wait_sec != null && <span className="shrink-0 text-xs text-muted-foreground">等待 {s.wait_sec}s</span>}
                  </li>
                ))}
              </ol>
            ) : <p className="text-sm text-muted-foreground">暂无测试步骤</p>}
          </CardContent>
        </Card>
        <Card>
          <h2 className="flex items-center gap-2 px-5 pb-3 pt-5 text-base font-semibold"><Target className="size-4 text-primary" aria-hidden="true" />预期结果</h2>
          <CardContent>
            <p className="whitespace-pre-wrap rounded-lg border bg-muted/40 px-3 py-2.5 text-sm leading-relaxed [overflow-wrap:anywhere]">
              {expected || "—"}
            </p>
          </CardContent>
        </Card>
      </div>

      <Card>
        <h2 className="flex items-center gap-2 px-5 pb-3 pt-5 text-base font-semibold"><ClipboardCheck className="size-4 text-primary" aria-hidden="true" />{badgeLabel} 评判</h2>
        <CardContent>
          {(manualVerdict || manualUtteranceVerdicts) && <p className="mb-2 text-sm">
            {manualVerdict && <>整例标记为{manualVerdict === "passed" ? "通过" : "失败"}。</>}
            {manualUtteranceVerdicts && <>单句标记见测试步骤。下方显示原始自动评判。</>}
          </p>}
          <ul className={parsed.length ? "divide-y rounded-lg border bg-muted/40" : undefined}>
            {parsed.length ? (
              parsed.map((p, i) => (
                <li key={i} className="px-3 py-2.5 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium [overflow-wrap:anywhere]">{p.expectation || "预期结果"}</span>
                    {p.result ? (
                      <Badge variant={p.result === "success" ? "pass" : p.result === "failed" ? "fail" : "secondary"}>
                        {manualVerdict && !manualUtteranceVerdicts && "手工"}
                        {p.result === "success" ? "通过" : p.result === "failed" ? "失败" : p.result === "needs_review" ? "需复核" : p.result}
                      </Badge>
                    ) : null}
                  </div>
                  {(!manualVerdict || manualUtteranceVerdicts) && <div className="mt-1.5 text-muted-foreground [overflow-wrap:anywhere]">{p.reason}</div>}
                </li>
              ))
            ) : (
              (!manualVerdict || manualUtteranceVerdicts) && <li className="text-sm text-muted-foreground">无解析结果</li>
            )}
          </ul>
          {Array.isArray(original) && original.length > 0 && <details className="mt-3 text-sm text-muted-foreground">
            <summary className="cursor-pointer">查看原始自动评判</summary>
            {original.map((item, i) => (
              <p key={i} className="mt-2 [overflow-wrap:anywhere]">
                {item.expectation || "预期结果"} · {item.result === "success" ? "通过" : item.result === "failed" ? "失败" : item.result}　{item.reason}
              </p>
            ))}
          </details>}
        </CardContent>
      </Card>

      <CaseMetricsPanels
        utteranceVerdicts={utteranceVerdicts}
        manualSteps={manualSteps}
        asr={detail.asr as never}
        latency={detail.latency as never}
        mos={detail.mos as never}
        asrFrames={detail.asrFrames}
        mosAudios={detail.mosAudios}
        utteranceLogs={detail.utteranceLogs}
      />

      {detail.report ? (
        <Card>
          <details>
            <summary className="cursor-pointer px-5 py-4 text-base font-semibold text-foreground marker:text-primary">
              <span className="ml-2 inline-flex items-center gap-2"><FileText className="size-4 text-primary" aria-hidden="true" />运行报告</span>
            </summary>
            <pre className="mx-5 mb-5 whitespace-pre-wrap rounded-lg border bg-muted/40 p-4 text-sm leading-relaxed [overflow-wrap:anywhere]">{formatBeijingLog(detail.report)}</pre>
          </details>
        </Card>
      ) : null}
    </div>
  );
}
