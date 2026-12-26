import { NextResponse } from "next/server";
import { cancelJob, readJob, resolveTimedOutStop, setJobPaused } from "@/lib/jobs";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(_: Request, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  const job = readJob(id);
  if (!job) return NextResponse.json({ error: "not found" }, { status: 404 });
  return NextResponse.json(job);
}

export async function PATCH(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const body = await req.json().catch(() => null);
  const action = body?.action;
  const isStopAction = action === "force-stop" || action === "confirm-stopped";
  if (!isStopAction && action !== "pause" && action !== "resume") {
    return NextResponse.json({ error: "任务操作无效" }, { status: 400 });
  }
  if (isStopAction && (!Number.isSafeInteger(body.attempt) || body.attempt < 1)) {
    return NextResponse.json({ error: "任务执行次数无效" }, { status: 400 });
  }
  const { id } = await ctx.params;
  try {
    const job = isStopAction ? resolveTimedOutStop(id, body.attempt, action) : setJobPaused(id, action === "pause");
    if (!job) return NextResponse.json({ error: "任务不存在" }, { status: 404 });
    return NextResponse.json(job);
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : String(error) }, { status: 409 });
  }
}

export async function DELETE(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  try {
    const job = cancelJob(id, { scheduleOnly: new URL(req.url).searchParams.get("scheduleOnly") === "1" });
    if (!job) return NextResponse.json({ error: "任务不存在" }, { status: 404 });
    return NextResponse.json(job);
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : String(error) }, { status: 409 });
  }
}
