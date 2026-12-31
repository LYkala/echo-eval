import { describeNoise } from "@/lib/dialogue-noise";
import { AudioLines, Camera, FileText, ListChecks, MessageSquareText } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DialogueOverview, TurnTimeline } from "@/components/dialogue-overview";
import { readDialogueDiagnostics } from "@/lib/dialogue-diagnostics";
import { readVoiceprintDiagnostic } from "@/lib/voiceprint-diagnostic";
import { readBargeSummary, verdicts, type BargeAttempt } from "@/lib/dialogue-barge";
import { bargeBreakdown, readDialogueMetrics, segmentColumns } from "@/lib/dialogue-metrics";
import fs from "node:fs";
import path from "node:path";
import { DialogueKeyLog } from "./dialogue-key-log";
import { VoiceScoringProgress } from "./voice-scoring-progress";
import { VoiceReplayPanel } from "./voice-replay-panel";
import { VoicePlatformHealth } from "./voice-platform-health";
import { VoiceSegmentMos } from "./voice-segment-mos";
import { VoiceSupplementary } from "./voice-supplementary";
import { turnTranscription } from "./turn-transcription";
import { recordingDetails } from "@/lib/voice-recording";
import { VoiceRecordingSummary } from "./voice-recording-summary";
import { VoiceMetricProgress } from "./voice-metric-progress";
import { TurnRecording } from "./turn-recording";
import { cloudMode } from "@/lib/cloud-mode";
import { hasReplayEvidence, listReplays } from "@/lib/voice-replay";
import {
  readAttemptCoverage,
  readDisplayMetrics,
  readVoiceScoring,
  voiceAttempt,
  voiceCaseDir,
  voiceReports,
} from "@/lib/cloud-voice-reports";
import { readCaptureSummary, readVoiceCase, recordingReviews, turnMetricNames } from "@/lib/cloud-voice-turns";
import type { JobMeta } from "@/lib/jobs";

function attemptsFor(job: JobMeta) {
  const latest = job.remote?.attempt || 1;
  return Array.from({ length: latest }, (_, index) => {
    const attempt = latest - index;
    return { attempt, dir: voiceAttempt(job.id, String(attempt)), base: `/api/runs/${job.id}/voice/${attempt}/` };
  });
}

function MetricGrid({ values }: { values: [string, string | undefined, string?][] }) {
  return (
    <dl className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
      {values.map(([label, value, percentiles]) => (
        <div key={label} className="rounded border p-3">
          <dt className="text-sm text-muted-foreground">{label}</dt>
          <dd className="font-semibold tabular-nums">{value || "—"}</dd>
          {percentiles && <dd className="mt-1 text-sm tabular-nums text-muted-foreground">{percentiles}</dd>}
        </div>
      ))}
    </dl>
  );
}

const ms = (value?: number) => typeof value === "number" && Number.isFinite(value) ? value + " ms" : "—";
const flag = (value?: boolean) => typeof value !== "boolean" ? "—" : value ? "是" : "否";
const rate = (n: number, total: number) => total ? (100 * n / total).toFixed(1) + "% (" + n + "/" + total + ")" : "—";

function Interruption({ row }: { row: BargeAttempt }) {
  return <div className="rounded-lg border bg-muted/30 p-3 text-sm">
    <strong>端侧打断 · {verdicts[row.outcome]}</strong>　{row.reason}
    <p className="mt-1 text-xs tabular-nums text-muted-foreground">
      首播至插话放音 {ms(row.actual_delay_ms)}
      {row.onset_candidate_ms != null && <> · 首播至开口候选 {ms(row.onset_candidate_ms)}（仅复核）</>}
      {row.onset_delay_ms != null && <> · 首播至实际开口 {ms(row.onset_delay_ms)}（时钟误差 ±{ms(row.clock_error_ms)}）</>}
      {" "}· 开口至停播请求 {ms(row.request_ms)} · 开口至端侧确认 {ms(row.stop_ms)}
      {" "}· 请求至清队列 {ms(row.flush_ms)} · 已识别 {flag(row.recognized)} · 识别一致 {flag(row.asr_match)} · 已接话 {flag(row.replied)}
    </p>
    {row.stop_pair_verified && row.outcome !== "passed" &&
      <p className="text-xs text-muted-foreground">请求和回执已配对，时差仅供排查，未计为打断成功。</p>}
    {row.acoustic_note && <p className="mt-1 text-xs text-muted-foreground">
      {row.acoustic_stop_ms != null && <>开口至录音停声候选 {ms(row.acoustic_stop_ms)} · </>}{row.acoustic_note}
    </p>}
  </div>;
}

function InterruptionSummary({ dir, job }: { dir: string; job: JobMeta }) {
  const plan = job.params?.dialogue_barge;
  if (!plan) return null;
  const report = readBargeSummary(dir);
  const detail = report && bargeBreakdown(report.rows);
  const policy = {second: "第 2 轮", even: "偶数轮", odd: "奇数轮", specified: "第 " + plan.turns.join("、") + " 轮"};
  return <section className="space-y-2 rounded-lg border border-primary/20 bg-accent/20 p-3 text-sm">
    <h4 className="font-semibold">端侧打断 · {policy[plan.policy]} · 首播后 {ms(plan.delayMs)} 插话 · 尾音后 {ms(plan.windowMs)} 截止</h4>
    {report ? <>
      <MetricGrid values={[
        ["端侧打断成功率", rate(report.passed, report.decided),
          "已确认 " + report.passed + " · 失败 " + report.failed],
        ["可判定覆盖率", rate(report.decided, report.rows.length),
          "未重叠 " + report.missed + " · 待确认 " + report.uncertain + " · 未执行 " + report.skipped],
        ["开口至端侧确认 · 成功样本均值", ms(report.mean), "按录音对齐人声起点，终点为设备清队列确认"],
      ]} />
      {detail && detail.overlap > 0 && <>
        <MetricGrid values={[
          ["已确认重叠", detail.overlap + " 次", "含已重叠但停播待确认的插话"],
          ["插话识别率", rate(detail.recognized, detail.overlap), "已取得可归属的非空正文"],
          ["插话后关联首播率", rate(detail.replied, detail.overlap), "有对应本次插话的新回复首播"],
        ]} />
        <div className="overflow-x-auto rounded border">
          <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
            <thead><tr>{["打断时延（ms）", "样本", "平均", "P50", "P90"].map(h => <th className="p-2 first:text-left" key={h}>{h}</th>)}</tr></thead>
            <tbody>{([["首播至实际开口", detail.onset], ["开口至停播请求", detail.request], ["请求至清队列", detail.flush],
              ["开口至端侧确认", detail.stop], ["开口至录音停声候选", detail.acoustic]] as const).map(([label, stats]) =>
                <tr key={label} className="border-t"><th className="p-2 text-left font-normal">{label}</th><td className="p-2">{stats.count}</td>
                  {[stats.mean, stats.p50, stats.p90].map((n, i) => <td key={i} className="p-2">{n?.toFixed(1) ?? "—"}</td>)}</tr>)}</tbody>
          </table>
        </div>
        <p className="text-xs text-muted-foreground">首播至开口按重叠样本统计。上表其余时延只统计打断成功且有对应证据的样本。停声候选仅供回听复核。</p>
        {detail.paired.stop.count > 0 && <div className="rounded border bg-card p-3 text-xs tabular-nums">
          <strong>停播事件配对 · {detail.paired.stop.count} 组</strong>
          <p>含重叠后停播原因待确认的样本。事件时差仅供排查，不能据此确认实际停声。</p>
          {([["开口至请求", detail.paired.request], ["请求至清队列", detail.paired.flush],
            ["开口至确认", detail.paired.stop]] as const).map(([label, stats]) =>
              <p key={label}>{label}（ms） · 平均 {stats.mean?.toFixed(1)} · P50 {stats.p50?.toFixed(1)} · P90 {stats.p90?.toFixed(1)}</p>)}
        </div>}
      </>}
      <details>
        <summary className="cursor-pointer text-primary">逐次打断结果与接话情况</summary>
        <div className="mt-2 max-h-96 space-y-2 overflow-auto">
          {report.rows.map(row => <div key={JSON.stringify([row.case_id, row.turn])}>
            <p className="mb-1 font-medium">用例 {row.case_id} · 第 {row.turn} 轮</p>
            <Interruption row={row} />
          </div>)}
        </div>
      </details>
    </> : <p>等待现场回传打断结果</p>}
    <p className="text-xs text-muted-foreground">打断成功率按可判定的重叠样本计算，覆盖率按计划插话次数计算。端侧确认反映播放器清队列，实际停声需回听。</p>
  </section>;
}

function DialogueDiagnostics({ dir }: { dir: string }) {
  const d = readDialogueDiagnostics(dir);
  if (!d) return null;
  return <div className="space-y-2 rounded-lg border bg-muted/30 p-3 text-sm tabular-nums">
    <h4 className="font-semibold">本次执行诊断</h4>
    {d.resumed > 0 && <p>换会话补播 {d.resumed} 轮。
      {d.starts.length > 0 && <>其中 {d.cases} 例能核对到 {d.starts.length} 个续测起点，含 ERROR {d.errors} 次、空闲超时 {d.idle} 次。</>}
    </p>}
    {d.early > 0 && <p>提前终稿 {d.early} 轮，其中 {d.truncated} 轮标记为疑似截断，{d.alsoResumed} 轮属于补播。各组可能重叠。</p>}
    {d.warnings.length > 0 && <p>连续有完整字幕但未见首播的提醒（用例 / 轮次） · {d.warnings.join("、")}</p>}
    {d.starts.length > 0 && <details className="text-xs text-muted-foreground">
      <summary className="cursor-pointer text-primary">查看续测起点（用例 / 轮次）</summary>
      <p className="mt-2 break-words">{d.starts.join("、")}</p>
    </details>}
  </div>;
}

function IndependentMetrics({ independent, segment, retries }: ReturnType<typeof readAttemptCoverage>) {
  if (!independent) return <VoiceSegmentMos segment={segment} retries={retries} />;
  const { played, text, recording } = independent;
  return (
    <section className="space-y-2 rounded-lg border bg-muted/30 p-3 text-sm tabular-nums">
      <h4 className="font-semibold">文本评分与录音分析 · 本次已纳入 {played} 轮问句</h4>
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-1">
          <p>回复文本可评 <strong>{text.eligible}</strong> 轮，其中已评分 <strong>{text.scored}</strong> 轮</p>
          <p className="text-xs text-muted-foreground">
            可评文本中，{text.inferred} 轮为推定归属，{text.standalone} 轮在重建会话后按单轮评估，
            {text.without_output} 轮缺少本轮首播证据。三类可重叠。
          </p>
        </div>
        <div className="space-y-1">
          <p>问句后检出语音候选 <strong>{recording.speech}</strong> 轮，其中仅凭录音独立切片 <strong>{recording.clip_ready}</strong> 轮</p>
          <p className="text-xs text-muted-foreground">
            观察窗口内未检出持续回复音 {recording.no_speech} 轮，证据不确定 {recording.uncertain} 轮，录音不可用 {recording.unavailable} 轮。
          </p>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">独立切片数不含日志辅助切片。播完确认、问答成功和 MOS 实际评分另行统计。</p>
      <VoiceSegmentMos segment={segment} retries={retries} />
    </section>
  );
}

function CaptureSummary({ dir }: { dir: string }) {
  const data = readCaptureSummary(dir);
  if (!data || (!data.compact && !data.missing)) return null;
  const delay = data.delay;
  return (
    <div className="space-y-2 rounded-lg border bg-muted/30 p-3 text-sm">
      <p><strong>本次采集了 {data.observed} 轮</strong> · {data.compact} 轮仅有 ASR 摘要 · {data.missing} 轮未见有效终稿</p>
      {data.compact > 0 && <p>设备日志只含文本长度，缺少原文的轮次无法计算字准率。可打开用例回看录屏字幕，后续请使用最新版 Agent 的 START.cmd。</p>}
      {delay.mean !== null && (
        <p className="tabular-nums">
          预计问句尾音至关联首播 · 平均 {delay.mean.toFixed(1)} ms · P50 {delay.p50?.toFixed(1)} ms · P90 {delay.p90?.toFixed(1)} ms
          <span className="ml-2 text-xs text-muted-foreground">仅统计单次发言且关联明确的 {delay.count} 轮，供排查，不计入正式首音时延。</span>
        </p>
      )}
    </div>
  );
}

export function CloudVoiceResults({ job }: { job: JobMeta }) {
  const attempts = attemptsFor(job);
  const latest = attempts[0];
  const overview = latest?.dir ? readDialogueMetrics(latest.dir) : undefined;
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h2 className="flex items-center gap-2 text-base font-semibold">
          <ListChecks className="size-4 text-primary" aria-hidden />
          主对话指标
        </h2>
        {overview && (
          <span className="text-xs text-muted-foreground">
            {overview.merged ? "已合并重跑 · 同一轮取最新结果 · " : ""}
            {overview.perMetric ? "各指标按有效样本统计，问答成功率单独计算" : "首字、首音、文本和外放 MOS 按问答成功轮统计"}
          </span>
        )}
      </div>
      {latest?.dir && <CaptureSummary dir={latest.dir} />}
      {overview && <DialogueOverview metrics={overview} />}
      {attempts.map(({ attempt, dir, base }) => {
        if (!dir) return null;
        if (attempt !== latest.attempt && !fs.existsSync(dir) && !job.voiceScoringByAttempt?.[attempt]) return null;
        const files = Object.entries(voiceReports).filter(
          ([, file]) => file.startsWith("quality/") && fs.existsSync(path.join(dir, "batch", file)),
        );
        const metrics = overview ? [] : readDisplayMetrics(dir);
        const counts = readAttemptCoverage(dir);
        const reviews = counts.recording || counts.environment
          ? recordingReviews(dir, new Set(job.results.map(row => row.case_id))) : [];
        const { coverage, independent, segment, health, supplementary } = counts;
        const scoring = readVoiceScoring(dir, job.voiceScoringByAttempt?.[attempt]);
        const voiceprint = readVoiceprintDiagnostic(dir);
        return (
          <Card key={attempt} className="space-y-3 p-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-sm font-semibold">第 {attempt} 次执行</h3>
              <VoiceScoringProgress status={scoring} />
            </div>
            {voiceprint && <section className="space-y-1 rounded-lg border border-amber-500/60 bg-amber-500/5 p-3 text-sm tabular-nums">
              <h4 className="font-semibold">声纹诊断</h4>
              {voiceprint.failure && <p>{voiceprint.failure}</p>}
              {voiceprint.restoreFailure && <p>{voiceprint.restoreFailure}</p>}
              {voiceprint.counts && <p className="text-muted-foreground">{voiceprint.counts}</p>}
              <p>{voiceprint.restoration}</p>
            </section>}
            {attempt !== latest.attempt && <CaptureSummary dir={dir} />}
            <DialogueDiagnostics dir={dir} />
            {job.params?.dialogue_noise && <section className="rounded-lg border bg-muted/30 p-3 text-sm">
              <h4 className="font-semibold">问句混噪 · {describeNoise(job.params.dialogue_noise)}</h4>
              <p>信噪比按合成音频计算。逐轮可回听实际送播问句和现场录音。</p>
            </section>}
            <InterruptionSummary dir={dir} job={job} />
            {!overview &&
              (metrics.length > 0 ? (
                <>
                  <p className="text-xs text-muted-foreground">本批原始口径 · 未取得完整的任务级问答统计</p>
                  <MetricGrid values={metrics} />
                </>
              ) : !independent && !segment && !supplementary && !counts.recording && !counts.environment && !counts.metricProgress && (!health || voiceprint?.noPlayback) && (
                <p className="text-sm text-muted-foreground">
                  {voiceprint?.noPlayback ? "本次未播放问句，无评分结果" : "等待主对话评分结果"}
                </p>
              ))}
            <VoicePlatformHealth health={health} />
            <VoiceMetricProgress metricProgress={counts.metricProgress} />
            <IndependentMetrics {...counts} />
            <VoiceSupplementary supplementary={supplementary} />
            <VoiceRecordingSummary recording={counts.recording} environment={counts.environment} />
            {reviews.length > 0 && <details className="text-sm">
              <summary className="cursor-pointer text-primary">按轮回听告警与待复核候选（{reviews.length} 轮）</summary>
              <ul className="mt-2 max-h-60 divide-y overflow-auto rounded-md border px-3">
                {reviews.map(({ caseId, turn, labels }, i) => <li key={i} className="flex flex-wrap items-baseline gap-x-3 py-2">
                  <a className="font-medium text-primary hover:underline"
                    href={`/runs/${encodeURIComponent(job.id)}/cases/${encodeURIComponent(caseId)}#attempt-${attempt}-turn-${turn}`}>
                    用例 {caseId} · 第 {turn} 轮
                  </a>
                  <span className="text-xs text-muted-foreground">{labels.join(" · ")}</span>
                </li>)}
              </ul>
            </details>}
            {coverage.length > 0 && (
              <details className="text-sm">
                <summary className="cursor-pointer">评分覆盖率与推定数量</summary>
                <p className="my-2 text-muted-foreground">分母按本批各项评分范围计算，端到端 MOS 按场统计。</p>
                <table className="w-full text-left tabular-nums">
                  <thead>
                    <tr>
                      <th>指标</th>
                      <th>有效 / 总数</th>
                      <th>覆盖率</th>
                      <th>其中推定</th>
                    </tr>
                  </thead>
                  <tbody>
                    {coverage.map((row) => (
                      <tr key={row.label} className="border-t">
                        <td className="py-1">{row.label}</td>
                        <td>
                          {row.scored} / {row.total} {row.unit}
                        </td>
                        <td>{row.percent}%</td>
                        <td>{row.inferred}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            )}
            <nav className="flex flex-wrap gap-4 text-sm">
              {files.map(([name]) => (
                <a
                  className="inline-flex items-center gap-1.5 text-primary hover:underline"
                  key={name}
                  href={base + encodeURIComponent(name)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <FileText className="size-3.5" aria-hidden />
                  {name === "turns.html" ? "查看逐轮评分" : name}
                </a>
              ))}
            </nav>
            {fs.existsSync(path.join(dir, "batch", "turn_results.csv")) && (
              <a className="text-sm text-primary hover:underline" href={base + "turn_results.csv"}>下载逐轮采集与时延明细</a>
            )}
            {cloudMode() && ["passed","failed","cancelled","error"].includes(job.status) &&
              !job.remote?.forceStopPending && fs.existsSync(dir) &&
              <ReplaySection url={base + "replay"} dir={dir} purged={job.mediaPurged} />}
          </Card>
        );
      })}
    </section>
  );
}

function ReplaySection({url, dir, purged}: {url:string; dir:string; purged?:boolean}) {
  try {
    return <VoiceReplayPanel url={url} initial={listReplays(dir)} available={!purged && hasReplayEvidence(dir)} />;
  } catch {
    return <p className="text-sm text-destructive">复算记录暂不可读，请检查服务器任务目录。</p>;
  }
}

function videoWarning(directory: string): string | undefined {
  const file = path.join(directory, "capture-status.json");
  try {
    if (fs.statSync(file).size > 256 * 1024) return undefined;
    const status = JSON.parse(fs.readFileSync(file, "utf8"));
    if (status.status === "screen_failed")
      return "录屏失败：" + (typeof status.error === "string" ? status.error : "请查看 Agent 日志");
    if (status.size_bytes > 256 * 1024 * 1024) return "录屏超过单文件 256 MiB 上限，已保存在 Agent 本机。";
    if (status.status === "partial") return "部分轮次缺少可对齐的录音。";
  } catch {
    /* Older attempts have no video status. */
  }
}

function replyDisplay(turn: ReturnType<typeof readVoiceCase>["turns"][number]) {
  if (turn.reply) return {
    text: turn.reply, label: turn.inferredCaption ? "推定字幕" : undefined,
    title: turn.inferredCaption ? "助手回复（推定字幕）" : "助手回复",
  };
  if (turn.interruptedCaption) return {
    text: turn.interruptedCaption, label: "中断时字幕 · 仅复核", title: "中断字幕（仅复核）",
  };
  if (turn.reviewReply) return {
    text: turn.reviewReply, label: "采集原文 · 仅复核", title: "采集原文（仅复核）",
  };
  const review = turn.captionReview;
  if (!review) return { title: "助手回复" };
  const draft = review.kind === "draft";
  const beforeStop = draft && review.stopRequested;
  const interrupted = !draft && review.interrupted;
  const others = review.others?.map((item, index) => ({
    title: `其他终稿 ${index + 1} · 归属待确认` + (item.interrupted ? " · 带中断标记，仅复核" : ""),
    text: item.text,
  }));
  return {
    text: review.text,
    label: draft ? "非终稿 · 仅复核" : interrupted ? "带中断标记的终稿 · 仅复核" : "终稿 · 归属待确认",
    title: draft ? (beforeStop ? "停播请求前的非终稿字幕（仅复核）" : "非终稿字幕（仅复核）")
      : interrupted ? "带中断标记的终稿（仅复核）" : "字幕终稿（归属待确认）",
    note: (beforeStop ? "这是停播请求前的字幕。" : "")
      + (review.multiple ? "本轮字幕对应不同回复标识，归属待确认。" : "")
      + (others?.length ? "上方为最近一份终稿。" : "")
      + "仅凭字幕无法确认回复已播完或可评分。",
    others,
  };
}

export function CloudVoiceCaseResults({ job, caseId }: { job: JobMeta; caseId: string }) {
  const attempts = attemptsFor(job).flatMap(({ attempt, dir, base }) => {
    if (!dir) return [];
    const { turns, mos } = readVoiceCase(dir, caseId);
    const directory = voiceCaseDir(dir, caseId);
    const hasVideo = fs.existsSync(path.join(directory, "capture.mp4"));
    const warning = videoWarning(directory);
    return turns.length || hasVideo || warning ? [{ attempt, base, turns, mos, hasVideo, warning }] : [];
  });
  if (!attempts.length) return <p>暂无已回传的逐轮结果。</p>;
  return (
    <div className="space-y-6">
      {attempts.map(({ attempt, base, turns, mos, hasVideo, warning }) => (
        <section key={attempt} className="space-y-3">
          <header className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold">第 {attempt} 次执行</h2>
            <p>
              端到端 MOS（整场，5 分制） <strong>{mos || "—"}</strong>
            </p>
          </header>
          {warning && <p className="text-sm text-muted-foreground">{warning}</p>}
          {hasVideo && (
            <Card>
              <details className="group p-4">
                <summary className="cursor-pointer text-sm font-semibold text-primary">
                  <Camera className="mx-2 inline size-4" aria-hidden />
                  查看整场录屏
                </summary>
                <video
                  className="mt-3 w-full max-w-3xl rounded-lg"
                  controls
                  preload="none"
                  aria-label="用例录屏"
                  src={base + "capture.mp4?" + new URLSearchParams({ case: caseId })}
                />
              </details>
            </Card>
          )}
          {turns.map((turn) => {
            const reply = replyDisplay(turn);
            const transcription = turnTranscription(turn.score);
            const execution = turn.score?.["测试执行"];
            const interaction = turn.score?.["设备交互"];
            const verdict = turn.score?.["问答结果"];
            const reason = turn.score?.["问答原因"];
            const finalProxy = turn.score?.["ASR文本事件"] === "ASR_FINAL";
            return (
              <Card key={turn.n} id={`attempt-${attempt}-turn-${turn.n}`} className="scroll-mt-20 space-y-4 p-4 sm:p-5">
                <header className="flex flex-wrap items-center gap-2">
                  <h3 className="flex items-center gap-2 font-semibold">
                    <MessageSquareText className="size-4 text-primary" aria-hidden />第 {turn.n} 轮
                  </h3>
                  {execution && (
                    <Badge variant={execution === "已完成" ? "pass" : execution === "未完成" ? "fail" : "secondary"}>
                      执行{execution}
                    </Badge>
                  )}
                  {interaction && (
                    <Badge variant={interaction === "成功" ? "pass" : interaction === "失败" ? "fail" : "secondary"}>
                      设备交互 · {interaction}
                    </Badge>
                  )}
                  {verdict && (
                    <Badge variant={verdict === "成功" ? "pass" : verdict === "失败" ? "fail" : "secondary"}>问答{verdict}</Badge>
                  )}
                  {!execution && <span className="text-sm text-muted-foreground">{reason || turn.status}</span>}
                  {turn.score?.["疑似截断"] === "是" && <Badge variant="running">疑似截断</Badge>}
                </header>
                {execution && (
                  <div className="space-y-1 text-xs text-muted-foreground">
                    {turn.score?.["执行说明"] && <p>执行 · {turn.score["执行说明"]}</p>}
                    {turn.score?.["交互说明"] && <p>交互 · {turn.score["交互说明"]}</p>}
                    {reason && <p>问答 · {reason}</p>}
                  </div>
                )}
                {turn.noise && <div className="space-y-2 rounded-lg border p-3 text-sm">
                  <p>问句混噪 · {turn.noise.assetName} · 合成信噪比 {turn.noise.measuredSnrDb} dB · 整体增益 {turn.noise.gainDb} dB
                    {" · "}{turn.noise.region === "annotated_speech" ? "按人声标注计量" : "按整段计量"}</p>
                  {turn.mixed !== undefined && <audio controls preload="none" className="h-10 w-full"
                    aria-label={`第 ${turn.n} 轮混噪问句`}
                    src={base + "question.wav?" + new URLSearchParams({case: caseId, turn: turn.mixed})} />}
                </div>}
                {turn.barge && <Interruption row={turn.barge} />}
                {turn.asrState && (
                  <p className="text-sm text-muted-foreground">
                    识别日志 · {turn.asrState}
                    {turn.setup === "unavailable" && " · 未能开启原文日志"}
                    {turn.setup === "enabled" && " · 开测前已开启原文日志"}
                    {turn.setup === "already_enabled" && " · 开测前已确认日志级别"}
                    {turn.diagnostics?.delay !== undefined && " · 预计尾音至关联首播 " + ms(turn.diagnostics.delay) + "（仅供排查）"}
                  </p>
                )}
                <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
                  <dt>参考问句</dt>
                  <dd className="whitespace-pre-wrap break-words">{turn.question || "暂无问句"}</dd>
                  <dt>ASR 识别文本</dt>
                  <dd className="whitespace-pre-wrap break-words">{turn.capturedAsr || turn.scoredAsr || "未取得识别文本"}</dd>
                  {turn.scoredAsr && turn.capturedAsr && turn.scoredAsr !== turn.capturedAsr && (
                    <>
                      <dt>ASR 评分原文</dt>
                      <dd className="whitespace-pre-wrap break-words">{turn.scoredAsr}</dd>
                    </>
                  )}
                  {turn.score?.["ASR 中间文本（未评分）"] && (
                    <>
                      <dt>ASR 中间文本（未评分）</dt>
                      <dd>{turn.score["ASR 中间文本（未评分）"]}</dd>
                    </>
                  )}
                  <dt>S50 回复</dt>
                  <dd className="whitespace-pre-wrap break-words">
                    {reply.label && <Badge variant={turn.reviewReply ? "secondary" : "running"} className="mr-2">{reply.label}</Badge>}
                    {reply.text || "未取得可归属的回复文本"}
                    {reply.note && <p className="mt-1 text-xs text-muted-foreground">{reply.note}</p>}
                    {!!reply.others?.length && <details className="mt-2">
                      <summary className="cursor-pointer text-xs font-medium text-primary">
                        查看其他终稿（{reply.others.length} 份，归属待确认）
                      </summary>
                      <ul className="mt-1 divide-y rounded-md border px-3">
                        {reply.others.map(item => <li key={item.title} className="py-2">
                          <p className="mb-1 text-xs text-muted-foreground">{item.title}</p>
                          {item.text}
                        </li>)}
                      </ul>
                    </details>}
                  </dd>
                </dl>
                {transcription && <section className="space-y-1 rounded-md border bg-muted/30 p-3 text-sm">
                  <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                    <h4 className="font-semibold">本机独立转写 · {transcription.status}</h4>
                    <span className="tabular-nums">独立内容分 · {transcription.content}</span>
                  </div>
                  {transcription.text && <p className="whitespace-pre-wrap break-words">{transcription.text}</p>}
                  {transcription.note && <p className="break-words text-xs">{transcription.note}</p>}
                  <p className="text-xs text-muted-foreground">根据现场回复录音独立识别，仅供复核，不替代设备 ASR 或回复终稿。</p>
                </section>}
                {hasVideo && turn.videoOffset !== undefined && ((!turn.capturedAsr && !turn.scoredAsr) || !turn.reply) && (
                  <details>
                    <summary className="cursor-pointer text-sm font-medium text-primary">回看本轮识别和回复字幕 · 约第 {turn.videoOffset} 秒</summary>
                    <video controls preload="none" className="mt-2 w-full max-w-3xl rounded-lg"
                      aria-label={`第 ${turn.n} 轮录屏`}
                      src={base + "capture.mp4?" + new URLSearchParams({ case: caseId }) + "#t=" + turn.videoOffset} />
                  </details>
                )}
                <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border/70 text-sm sm:grid-cols-6">
                  {turnMetricNames.map((key, i) => i === 2 ? (
                    <div key={key} className="col-span-2 bg-card px-3 py-2.5">
                      <dt className="text-xs text-muted-foreground">端到端首音时延 (ms)</dt>
                      <dd className="mt-1 flex flex-wrap gap-x-4 font-semibold tabular-nums">
                        <span><span className="text-xs font-normal text-muted-foreground">设备首播 </span>{turn.score?.[segmentColumns.tail_to_output_ms] || "—"}</span>
                        <span><span className="text-xs font-normal text-muted-foreground">录音首音 </span>{turn.score?.[key] || "—"}</span>
                      </dd>
                    </div>
                  ) : (
                    <div key={key} className="bg-card px-3 py-2.5">
                      <dt className="text-xs text-muted-foreground">
                        {
                          [
                            "ASR 准确率",
                            finalProxy ? "仅终稿 (ms)" : "ASR 首字 (ms)",
                            "录音首音 (ms)",
                            "文本质量 / 100",
                            "外放 MOS / 5",
                          ][i]
                        }
                      </dt>
                      <dd className="mt-1 font-semibold tabular-nums">{turn.score?.[key] || "—"}</dd>
                    </div>
                  ))}
                </dl>
                {finalProxy && <p className="text-xs text-muted-foreground">本轮仅记录到终稿，未计入首字时延。</p>}
                {turn.score?.["ASR 尾字判定"] && <p className="text-xs tabular-nums text-muted-foreground">
                  ASR 尾字 · {turn.score["ASR 尾字判定"]}
                  {turn.score["ASR 尾字时延原值(ms)"] && <> · 原值 {turn.score["ASR 尾字时延原值(ms)"]} ms</>}
                  {turn.score["终稿修订号"] && <> · 修订 {turn.score["终稿修订号"]}</>}
                  {turn.score["录音时钟误差上限(ms)"] && <> · 时钟误差 ±{turn.score["录音时钟误差上限(ms)"]} ms</>}
                  {turn.score["ASR 尾字说明"] && <> · {turn.score["ASR 尾字说明"]}</>}
                </p>}
                {turn.score?.["端侧日志 上行首包到识别首字（ms）"] && <p className="text-xs tabular-nums text-muted-foreground">
                  端侧上行首包至识别首字 {turn.score["端侧日志 上行首包到识别首字（ms）"]} ms
                </p>}
                {turn.score && Object.keys(turn.score).some(key => key.startsWith("波形候选 ") && turn.score?.[key]) &&
                  <p className="rounded border bg-muted/30 p-2 text-xs tabular-nums">
                    波形补算（候选，未计入正式均值） · {Object.entries(turn.score)
                      .filter(([key, value]) => key.startsWith("波形候选 ") && value)
                      .map(([key, value]) => key.slice(5).replace("(ms)", "") + " " + value + " ms").join(" · ")}
                  </p>}
                {turn.score && <TurnTimeline score={turn.score} />}
                <div className="space-y-1">
                  <h4 className="flex items-center gap-1.5 text-sm font-medium">
                    <AudioLines className="size-4 text-primary" aria-hidden />
                    本轮录音
                  </h4>
                  <TurnRecording turn={turn.n} details={recordingDetails(turn.score)}
                    preload={turn.n === 1 && attempt === attempts[0].attempt ? "metadata" : "none"}
                    src={turn.audio === undefined ? undefined
                      : base + "microphone.wav?" + new URLSearchParams({ case: caseId, turn: turn.audio })} />
                </div>
                <DialogueKeyLog log={turn.log} question={turn.question} input={turn.capturedAsr ?? turn.scoredAsr}
                  reply={reply}
                  context={`${job.id} · 用例 ${caseId} · 第 ${attempt} 次执行 · 第 ${turn.n} 轮`} />
                <details className="space-y-2 border-t pt-3 text-sm">
                  <summary className="cursor-pointer font-medium">执行与评分依据</summary>
                  <div className="flex flex-wrap gap-2 text-xs">
                    {["问句标注来源", "ASR文本事件", "ASR 归属", "回复归属", "首音定位", "播报切分"].map((key) => {
                      const basis = turn.score?.[key];
                      return basis ? (
                        <span
                          key={key}
                          className={
                            basis.includes("推定") ? "rounded border border-amber-500 px-2 py-1" : "rounded border px-2 py-1"
                          }
                        >
                          {key} · {basis}
                        </span>
                      ) : null;
                    })}
                  </div>
                  {turn.note && <p className="break-words text-xs leading-relaxed text-muted-foreground">{turn.note}</p>}
                </details>
              </Card>
            );
          })}
        </section>
      ))}
    </div>
  );
}
