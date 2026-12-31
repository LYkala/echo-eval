import fs from "node:fs";
import { NextResponse } from "next/server";
import { pendingAgentEnvCheck } from "@/lib/agent-env-check";
import { getAgentState } from "@/lib/agent-state";
import { pendingUpdate } from "@/lib/assistant-update";
import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { validAgentId } from "@/lib/cloud-agent-config";
import { cloudMode } from "@/lib/cloud-mode";
import { readJobPathLatency } from "@/lib/job-path-latency";
import { agentHasActiveJob, cancelJob, DeviceBusyError, rerunJobOverwrite, type JobMeta } from "@/lib/jobs";
import { liveBusy } from "@/lib/live-session";
import { moduleCaseEvidence, moduleCaseRows, moduleElementPage, moduleEvaluation, readModuleJob } from "@/lib/module-evaluation";
import { isModuleBatchScope, isModuleResultFilter, moduleStatusMatches, type ModuleResultFilter } from "@/lib/module-result-filter";
import { activeModuleScan, listModuleScans, moduleImage, modulePackageValid, MODULE_MAX_FRAMES,
  publicModuleScan, queueModuleScan, readModuleScan, type ModuleScan } from "@/lib/module-scan-store";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const json = (body: unknown, status = 200) => NextResponse.json(body, {
  status, headers: { "Cache-Control": "private, no-store" },
});

function authorize(req: Request) {
  return cloudMode() ? rejectCloudAdmin(req, new URL(req.url).origin) : json({ error: "模块测试需要云端控制台和现场 Agent" }, 404);
}

function scanDetail(scan: ModuleScan, job: JobMeta | null, requestedPage: number, resultFilter: ModuleResultFilter) {
  const summary = publicModuleScan(scan);
  const caseRows = job ? moduleCaseRows(scan, job) : new Map();
  const page = moduleElementPage(scan.elements ?? [], caseRows, resultFilter, requestedPage);
  return { ...summary, ...page, resultFilter,
    evaluation: job ? moduleEvaluation(scan, job, caseRows, page.elements) : null,
    executionError: scan.status === "started" && !job ? "评测记录不可用，请重新发起模块测试。" : undefined };
}

export async function GET(req: Request) {
  const rejected = await authorize(req);
  if (rejected) return rejected;
  const query = new URL(req.url).searchParams;
  const id = query.get("id");
  if (!id) return json({ items: listModuleScans().map((item) => {
    const job = readModuleJob(item);
    return { ...item, evaluationStatus: job?.status };
  }) });
  const scan = readModuleScan(id);
  if (!scan) return json({ error: "未找到模块任务" }, 404);
  const image = query.get("frame");
  if (image === null) {
    const job = readModuleJob(scan);
    const caseId = query.get("case");
    if (caseId !== null) {
      const evidence = job && scan.elements?.some((element) => element.caseId === caseId) && moduleCaseEvidence(job, caseId);
      return evidence ? json(evidence) : json({ error: "该用例的评测证据尚未上传" }, 404);
    }
    if (query.get("metrics") === "1") return json(job ? await readJobPathLatency(job) : null);
    const resultFilter = query.get("result") ?? "all";
    if (!isModuleResultFilter(resultFilter)) return json({ error: "无效的评测结果筛选" }, 400);
    return json(scanDetail(scan, job, Number(query.get("page")), resultFilter));
  }
  if (!/^\d{1,2}$/.test(image) || Number(image) >= scan.frameCount) return json({ error: "未找到截图" }, 404);
  try {
    return new NextResponse(new Uint8Array(fs.readFileSync(moduleImage(id, Number(image)))), { headers: {
      "Content-Type": "image/png", "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
    } });
  } catch {
    return json({ error: "未找到截图" }, 404);
  }
}

export async function PATCH(req: Request) {
  const rejected = await authorize(req);
  if (rejected) return rejected;
  const body = await req.json().catch(() => null);
  if (typeof body?.id !== "string" || !["stop", "rerun-case", "rerun-batch"].includes(body.action)) {
    return json({ error: "无效的模块测试操作" }, 400);
  }
  const scan = readModuleScan(body.id);
  const job = scan && readModuleJob(scan);
  if (!scan || !job) return json({ error: "模块评测任务不存在" }, 404);
  if (body.action === "stop") {
    cancelJob(job.id);
    return json({ ok: true });
  }
  const { action, caseId, scope } = body;
  const resultFilter = body.result ?? "all";
  if (!isModuleResultFilter(resultFilter)) return json({ error: "无效的评测结果筛选" }, 400);
  if (action === "rerun-case" && (typeof caseId !== "string" || !scan.elements?.some((element) => element.caseId === caseId && !element.risk))) {
    return json({ error: "未找到可执行的模块用例" }, 404);
  }
  if (["scheduled", "queued", "running"].includes(job.status)) return json({ error: "请在当前模块任务结束后重跑用例" }, 409);
  try {
    let selection: Parameters<typeof rerunJobOverwrite>[1] = { mode: "case", caseId };
    if (action === "rerun-batch") {
      if (!isModuleBatchScope(scope)) return json({ error: "无效的批量重跑范围" }, 400);
      const caseIds = Array.from(moduleCaseRows(scan, job).values())
        .filter(({ status }) => moduleStatusMatches(status, scope)).map(({ id }) => id);
      if (!caseIds.length) return json({ error: "所选范围没有可重跑的用例" }, 400);
      selection = { mode: "cases", caseIds };
    }
    const queued = rerunJobOverwrite(job.id, selection);
    return json(scanDetail(scan, queued, body.page, resultFilter), 202);
  } catch (error) {
    return json({ error: error instanceof Error ? error.message : "无法重跑模块用例" }, error instanceof DeviceBusyError ? 409 : 400);
  }
}

export async function POST(req: Request) {
  const rejected = await authorize(req);
  if (rejected) return rejected;
  const body = await req.json().catch(() => null);
  const app = typeof body?.app === "string" ? body.app.trim() : "";
  const tab = typeof body?.tab === "string" ? body.tab.trim() : "";
  const packageName = typeof body?.packageName === "string" ? body.packageName.trim() : "";
  const agentId = body?.agentId;
  const maxFrames = body?.maxFrames ?? MODULE_MAX_FRAMES;
  if (!validAgentId(agentId) || !app || !tab || app.length > 80 || tab.length > 80 || /[\u0000-\u001f\u007f]/.test(app + tab) ||
      (packageName && !modulePackageValid(packageName)) || !Number.isInteger(maxFrames) || maxFrames < 1 || maxFrames > MODULE_MAX_FRAMES ||
      typeof body?.textMode !== "boolean") return json({ error: "请检查设备、App、页签、包名或截图上限" }, 400);
  const state = getAgentState(agentId);
  if (!state?.connectionId || !state.deviceOk) return json({ error: "现场 Agent 离线或尚未连接 S50" }, 409);
  if (!state.moduleScanSupported || !state.moduleRealtimeSupported) {
    return json({ error: "该现场 Agent 暂不支持实时模块测试，请更新并重启 Agent" }, 409);
  }
  if (agentHasActiveJob(agentId, true) || liveBusy(agentId) || pendingUpdate(agentId) ||
      pendingAgentEnvCheck(agentId, state.connectionId) || activeModuleScan(agentId)) {
    return json({ error: "设备正在执行其他任务，请稍后再试" }, 409);
  }
  const scan = queueModuleScan({ agentId, app, tab, packageName, maxFrames, textMode: body.textMode }, state.connectionId);
  return json(publicModuleScan(scan), 201);
}
