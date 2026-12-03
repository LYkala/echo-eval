import { NextResponse } from "next/server";
import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { cloudAgentSettings, issueAgentToken, validAgentId } from "@/lib/cloud-agent-config";
import { cloudMode } from "@/lib/cloud-mode";
import { listJobs } from "@/lib/jobs";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const json = (body: unknown, status = 200) => NextResponse.json(body, {
  status, headers: { "Cache-Control": "private, no-store" },
});

export async function GET(req: Request) {
  if (!cloudMode()) return json({ error: "现场 Agent 配置仅用于云端控制台" }, 404);
  const rejected = await rejectCloudAdmin(req, new URL(req.url).origin);
  if (rejected) return rejected;
  return json(cloudAgentSettings());
}

export async function PUT(req: Request) {
  if (!cloudMode()) return json({ error: "现场 Agent 配置仅用于云端控制台" }, 404);
  const rejected = await rejectCloudAdmin(req, new URL(req.url).origin);
  if (rejected) return rejected;
  const body = await req.json().catch(() => null);
  const agentId = typeof body?.agentId === "string" ? body.agentId.trim() : "";
  if (!validAgentId(agentId)) {
    return json({ error: "Agent 标识应以字母或数字开头，最多 64 个字符，可包含点、下划线和连字符" }, 400);
  }
  if (listJobs().some((job) => job.remote && job.status === "running")) {
    return json({ error: "现场 Agent 正在执行任务，请在任务结束后更换令牌" }, 409);
  }
  return json(issueAgentToken(agentId));
}
