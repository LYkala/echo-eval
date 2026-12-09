import { NextResponse } from "next/server";
import { readAgentTask, startAgentTask, stopAgentTask } from "@/lib/agent-tasks";
import { hasActiveCalibrateJob } from "@/lib/calibrate-jobs";
import { hasActiveRunJob } from "@/lib/jobs";
import { validAgentId } from "@/lib/cloud-agent-config";
import { cloudMode } from "@/lib/cloud-mode";
import { readCloudAgentTask, startCloudAgentTask, stopCloudAgentTask } from "@/lib/cloud-agent-task";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export function GET(request: Request) {
  const id = new URL(request.url).searchParams.get("id");
  const job = cloudMode() ? readCloudAgentTask(id ?? undefined) : readAgentTask(id ?? undefined);
  if (id && !job) return NextResponse.json({ error: "找不到该任务" }, { status: 404 });
  return NextResponse.json({ job }, { headers: { "Cache-Control": "no-store" } });
}

export async function POST(request: Request) {
  const body = await request.json().catch(() => null) as { task?: unknown; agentId?: unknown } | null;
  const task = typeof body?.task === "string" ? body.task.trim() : "";
  if (!task || task.length > 1000) {
    return NextResponse.json({ error: "请输入 1 到 1000 个字符的任务" }, { status: 400 });
  }

  const agentId = body?.agentId;
  if (agentId !== undefined && !validAgentId(agentId)) {
    return NextResponse.json({ error: "无效的现场设备" }, { status: 400 });
  }
  const cloud = cloudMode();
  if (!cloud && (hasActiveRunJob() || hasActiveCalibrateJob())) {
    return NextResponse.json({ error: "S50 正在执行测试或校准，请等待完成后再试" }, { status: 409 });
  }
  try {
    return NextResponse.json({ job: cloud ? startCloudAgentTask(task, agentId) : startAgentTask(task) }, { status: 202 });
  } catch (error) {
    console.warn("启动任务式评测失败", error);
    return NextResponse.json({
      error: error instanceof Error ? error.message : "无法启动任务式评测",
    }, { status: 409 });
  }
}

export function DELETE(request: Request) {
  const id = new URL(request.url).searchParams.get("id");
  if (!id) return NextResponse.json({ error: "缺少任务 ID" }, { status: 400 });
  const job = cloudMode() ? stopCloudAgentTask(id) : stopAgentTask(id);
  if (!job) return NextResponse.json({ error: "找不到该任务" }, { status: 404 });
  return NextResponse.json({ job });
}
