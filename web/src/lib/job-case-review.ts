import { caseCaptureKey, getCaseDetail, type JobMeta } from "./jobs";
import { getJobCaseStatus, getManualCaseVerdict, getManualUtteranceVerdicts, storedCaseSteps, type UtteranceVerdict } from "./job-case-status";
import { readJobUtteranceVerdicts } from "./job-path-success";

/** Apply the review when reading results. Keep all captured files available for undo. */
export async function readReviewedCaseDetail(jobId: string, caseId: string, job?: JobMeta) {
  const detail = getCaseDetail(jobId, caseId, job);
  if (!detail) return null;
  const manualVerdict = getManualCaseVerdict(detail.job, caseId);
  const manualUtteranceVerdicts = getManualUtteranceVerdicts(detail.job, caseId);
  const progress = detail.job.progress?.cases?.find(row => row.case_id === caseId);
  const automaticStatus = getJobCaseStatus(detail.result, progress, detail.job.status);
  const recorded = manualVerdict ? undefined : (await readJobUtteranceVerdicts(detail.job))?.[caseId];
  const steps = storedCaseSteps(detail.caseJson);
  const count = Math.max(steps.length, detail.latency?.utterances?.length ?? 0, recorded?.length ?? 0);
  const utteranceVerdicts = Array.from({length: count}, (_, i): UtteranceVerdict =>
    manualUtteranceVerdicts?.[i + 1] ?? manualVerdict ??
    (recorded ? recorded[i] ?? null : automaticStatus === "passed" ? "passed" : null));
  const original = detail.evaluation ?? detail.runMeta?.evaluation;
  const parsed = Array.isArray(original?.result_parsed) ? original.result_parsed : [];
  const passed = manualVerdict === "passed";
  const wholeCaseReview = manualVerdict && !manualUtteranceVerdicts;
  const evaluation = wholeCaseReview ? {
    ...original, passed,
    result_parsed: parsed.map((item: Record<string, unknown>) => ({
      ...item, result: passed ? "success" : "failed", reason: passed ? "整例手工标记为通过" : "整例手工标记为失败",
    })),
  } : original;
  return {
    ...detail, manualVerdict, manualUtteranceVerdicts, automaticStatus, utteranceVerdicts, evaluation,
    captureKey: caseCaptureKey(detail.result.run_dir),
    caseJson: detail.caseJson && { ...detail.caseJson, steps },
    originalEvaluation: wholeCaseReview ? original : undefined,
    result: manualVerdict ? { ...detail.result, passed } : detail.result,
  };
}
