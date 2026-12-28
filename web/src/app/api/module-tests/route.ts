import fs from "node:fs";
import { NextResponse } from "next/server";
import { pendingAgentEnvCheck } from "@/lib/agent-env-check";
import { getAgentState } from "@/lib/agent-state";
import { pendingUpdate } from "@/lib/assistant-update";
import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { validAgentId } from "@/lib/cloud-agent-config";
import { cloudMode } from "@/lib/cloud-mode";
import { agentHasActiveJob } from "@/lib/jobs";
import { liveBusy } from "@/lib/live-session";
import { activeModuleScan, listModuleScans, moduleImage, modulePackageValid, MODULE_MAX_FRAMES,
  publicModuleScan, queueModuleScan, readModuleScan } from "@/lib/module-scan-store";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const json = (body: unknown, status = 200) => NextResponse.json(body, {
  status, headers: { "Cache-Control": "private, no-store" },
});

function authorize(req: Request) {
  return cloudMode() ? rejectCloudAdmin(req, new URL(req.url).origin) : json({ error: "模块测试需要云端控制台和现场 Agent" }, 404);
}

export async function GET(req: Request) {
  const rejected = await authorize(req);
  if (rejected) return rejected;
  const query = new URL(req.url).searchParams;
  const id = query.get("id");
  if (!id) return json({ items: listModuleScans() });
  const scan = readModuleScan(id);
  if (!scan) return json({ error: "未找到模块任务" }, 404);
  const image = query.get("frame");
  if (image === null) return json(publicModuleScan(scan, true));
  if (!/^\d{1,2}$/.test(image) || Number(image) >= scan.frameCount) return json({ error: "未找到截图" }, 404);
  try {
    return new NextResponse(new Uint8Array(fs.readFileSync(moduleImage(id, Number(image)))), { headers: {
      "Content-Type": "image/png", "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
    } });
  } catch {
    return json({ error: "未找到截图" }, 404);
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
