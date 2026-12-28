import { validNoisePlan } from "@/lib/dialogue-noise";
import { validateDialogueSequence } from "@/lib/dialogue-sequence";
import { NextResponse } from "next/server";
import { validAgentId } from "@/lib/cloud-agent-config";
import { BUILTIN_DATASET_ID, BUILTIN_V012_ID, getDataset } from "@/lib/datasets";
import { createAndStartJob, ensureDemoJob, listJobs, listJobsForMetrics, listJobSummaries, readActiveRunJob, readJob } from "@/lib/jobs";
import { runEnvCheck } from "@/lib/env-check";
import { readJobsMediaBytes } from "@/lib/job-media";
import { readJobPathLatency, type JobLatency } from "@/lib/job-path-latency";
import { readJobsPathSuccess } from "@/lib/job-path-success";
import { readRunParamDefaults, sanitizeOverrides, validBargePlan, type RunParamOverrides } from "@/lib/run-params";
import { cloudMode } from "@/lib/cloud-mode";
import { makeBackgroundPlan } from "@/lib/concurrency-config";
import { readDisplayMetrics, readVoiceScoring, voiceAttempt } from "@/lib/cloud-voice-reports";
import { runPageSizes } from "@/lib/run-list-query";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const params = new URL(req.url).searchParams;
  const view = params.get("view");
  if (view === "active") {
    const agentId = params.get("agentId") ?? undefined;
    if (agentId !== undefined && !validAgentId(agentId)) {
      return NextResponse.json({ error: "无效的现场 Agent 标识" }, { status: 400 });
    }
    const active = readActiveRunJob(params.get("id") || undefined, cloudMode() ? agentId : undefined);
    const { job } = active;
    if (job?.taskType === "dialogue-voice") {
      const attempt = job.remote?.attempt || 1;
      const dir = voiceAttempt(job.id, String(attempt));
      return NextResponse.json({ job: {
        ...job, voiceMetrics: dir ? readDisplayMetrics(dir) : [],
        voiceScoring: dir ? readVoiceScoring(dir, job.voiceScoringByAttempt?.[attempt]) : undefined,
      } });
    }
    return NextResponse.json(active);
  }
  if (view === "summary") {
    ensureDemoJob();
    return NextResponse.json({ items: listJobSummaries() });
  }
  let ids: string[] | undefined;
  const requestedIds = params.get("ids");
  if (requestedIds !== null && (view === "media-bytes" || view === "path-latency" ||
      view === "utterance-success" || view === "path-success")) {
    ids = requestedIds ? requestedIds.split(",") : [];
    if (ids.length > runPageSizes[runPageSizes.length - 1] ||
        ids.some(id => !/^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/.test(id))) {
      return NextResponse.json({ error: "任务 ID 列表无效" }, { status: 400 });
    }
    ids = [...new Set(ids)];
  }
  if (view === "media-bytes") {
    const jobs = listJobs({ includeMetrics: false, ids });
    if (!jobs.length) return NextResponse.json({ items: {} });
    const { data, status } = await readJobsMediaBytes(jobs);
    return NextResponse.json(data, { status });
  }
  if (view === "utterance-success" || view === "path-success") {
    const { data, status } = await readJobsPathSuccess(listJobsForMetrics(["path-success"], ids).filter((job) => job.taskType !== "dialogue-voice"));
    return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
  }
  if (view === "path-latency") {
    const jobs = listJobsForMetrics(["path-latency"], ids).filter((job) => job.taskType !== "dialogue-voice");
    const entries: Array<[string, JobLatency]> = [];
    for (let offset = 0; offset < jobs.length; offset += 3) {
      const batch = await Promise.all(jobs.slice(offset, offset + 3).map(async (job): Promise<[string, JobLatency]> =>
        [job.id, await readJobPathLatency(job)]
      ));
      entries.push(...batch);
    }
    return NextResponse.json({ items: Object.fromEntries(entries) });
  }
  ensureDemoJob();
  return NextResponse.json({ items: listJobs() });
}

export async function POST(req: Request) {
  const body = (await req.json().catch(() => null)) as {
    datasetId?: string;
    dialogueSequence?: unknown;
    scheduledAt?: string;
    agentId?: unknown;
    concurrency?: number;
    caseId?: string | null;
    backend?: "auto" | "vl" | "mock";
    demo?: boolean;
    params?: RunParamOverrides;
  } | null;
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return NextResponse.json({ error: "无效的开测请求" }, { status: 400 });
  }

  if (body.scheduledAt !== undefined && (typeof body.scheduledAt !== "string" || !body.agentId || body.demo || !cloudMode())) {
    return NextResponse.json({ error: "请指定云端设备与有效的预约时间" }, { status: 400 });
  }
  if (body.dialogueSequence !== undefined && (!cloudMode() || !body.agentId || body.demo ||
      process.env.ECHO_EVAL_DEMO === "1" || body.caseId || body.concurrency !== undefined ||
      body.params?.dialogue_environment !== undefined || body.params?.dialogue_voiceprint ||
      body.params?.dialogue_adb_wake === false)) {
    return NextResponse.json({error: "按语言开测需要指定现场设备、ADB 唤醒并关闭声纹和背景流"}, {status: 400});
  }
  if (body.demo) {
    // Always re-copy fixtures so「打开演示任务」不会卡在旧的单用例缓存上。
    const job = ensureDemoJob({ force: true });
    return NextResponse.json(job);
  }

  const datasetId = body.datasetId;
  if (typeof datasetId !== "string" || !datasetId) {
    return NextResponse.json({ error: "缺少 datasetId" }, { status: 400 });
  }
  const { agentId } = body;
  if (agentId !== undefined && !validAgentId(agentId)) {
    return NextResponse.json({ error: "无效的现场 Agent 标识" }, { status: 400 });
  }

  if (
    datasetId !== BUILTIN_DATASET_ID &&
    datasetId !== BUILTIN_V012_ID &&
    datasetId !== "__builtin_v011__" &&
    !getDataset(datasetId)
  ) {
    return NextResponse.json({ error: "数据集不存在" }, { status: 404 });
  }

  if (body.params?.wake_check_enabled !== undefined && typeof body.params.wake_check_enabled !== "boolean") {
    return NextResponse.json({ error: "无效的唤醒确认开关" }, { status: 400 });
  }
  if (body.params?.asr_semantic_enabled !== undefined && typeof body.params.asr_semantic_enabled !== "boolean") {
    return NextResponse.json({ error: "无效的 ASR 转写语义评判开关" }, { status: 400 });
  }
  if (body.params?.dialogue_voiceprint !== undefined && typeof body.params.dialogue_voiceprint !== "boolean") {
    return NextResponse.json({error: "无效的声纹注册开关"}, {status: 400});
  }
  if (body.params?.dialogue_noise !== undefined && (body.demo || !cloudMode() || !validNoisePlan(body.params.dialogue_noise))) {
    return NextResponse.json({error: "请检查混噪类型、素材编号和信噪比（-20 至 40 dB）"}, {status: 400});
  }
  if (body.params?.dialogue_barge !== undefined && !validBargePlan(body.params.dialogue_barge)) {
    return NextResponse.json({error: "打断设置无效，请检查轮次、插话延时和判定窗口"}, {status: 400});
  }
  const grouping = body.params?.voiceprint_grouping;
  if (grouping !== undefined && grouping !== "auto" && grouping !== "balanced" && grouping !== "three-first") {
    return NextResponse.json({error: "无效的声纹分组方式"}, {status: 400});
  }
  const quiet = body.params?.dialogue_reply_quiet_sec;
  if (body.params?.dialogue_adb_wake !== undefined && typeof body.params.dialogue_adb_wake !== "boolean") {
    return NextResponse.json({error: "无效的 ADB 唤醒开关"}, {status: 400});
  }
  if (quiet !== undefined && (!Number.isSafeInteger(quiet) || quiet < 1)) {
    return NextResponse.json({error: "主对话追问等待秒数必须是正整数"}, {status: 400});
  }
  if (body.params?.dialogue_case_video !== undefined && typeof body.params.dialogue_case_video !== "boolean") {
    return NextResponse.json({error: "无效的主对话录屏开关"}, {status: 400});
  }
  if (body.params?.dialogue_environment !== undefined &&
      (typeof body.params.dialogue_environment !== "string" || !/^(?:builtin|[0-9a-f]{64})$/.test(body.params.dialogue_environment))) {
    return NextResponse.json({error:"安装包版本标识无效"}, {status:400});
  }
  const params = sanitizeOverrides(body.params);
  params.use_text_interface ??= readRunParamDefaults().use_text_interface;
  const backend = body.backend === "mock" || body.backend === "vl" ? body.backend : "auto";
  const env = cloudMode() ? null : runEnvCheck(params.use_text_interface);

  // If environment not ready, only allow mock demo
  if (env && !env.ok) {
    if (backend !== "mock" && !body.demo) {
      return NextResponse.json(
        {
          error: "环境检查未通过，无法启动真机测试。可先用演示任务预览界面，或修复 ADB/设备后重试。",
          env,
        },
        { status: 409 }
      );
    }
    // mock without device still needs adb for record — force demo job
    const job = ensureDemoJob();
    return NextResponse.json({ ...job, note: "环境未就绪，已返回演示任务" });
  }

  try {
    const background = makeBackgroundPlan(body.concurrency);
    const sequence = body.dialogueSequence === undefined ? undefined
      : await validateDialogueSequence(body.dialogueSequence, params.dialogue_barge);
    if (sequence) {
      if (sequence[0].datasetId !== datasetId) throw Error("首个用例集与执行顺序不一致");
      params.dialogue_environment = sequence[0].environment;
    }
    const job = createAndStartJob({
      datasetId, sequence,
      scheduledAt: body.scheduledAt,
      agentId,
      background,
      caseId: sequence?.[0].caseId || body.caseId || null,
      backend,
      params,
    });
    return NextResponse.json(job);
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 409 });
  }
}

export async function PATCH(req: Request) {
  const body = (await req.json()) as { id?: string; action?: string };
  if (!body.id) return NextResponse.json({ error: "缺少 id" }, { status: 400 });
  if (body.action === "refresh") {
    const job = readJob(body.id);
    if (!job) return NextResponse.json({ error: "not found" }, { status: 404 });
    return NextResponse.json(job);
  }
  return NextResponse.json({ error: "unknown action" }, { status: 400 });
}
