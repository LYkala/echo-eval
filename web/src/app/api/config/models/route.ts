import { NextResponse } from "next/server";
import { runPythonModule, runPythonSettings } from "@/lib/python-settings";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function modelSettings(body?: unknown) {
  return runPythonSettings("echo_eval.judge.model_settings", "模型配置", body);
}

export async function GET() {
  const { data, status } = await modelSettings();
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

let saveQueue = Promise.resolve();
export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  if (typeof body?.profile !== "string" || !/^[A-Za-z0-9_.-]{1,128}$/.test(body.profile)) {
    return NextResponse.json({ error: "请选择要测试的模型" }, { status: 400 });
  }
  const { data, status } = await runPythonModule("echo_eval.judge.model_settings", "模型测试", {
    args: ["test"], body: {profile: body.profile}, timeoutMs: 135_000,
  });
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

export async function PUT(request: Request) {
  const body = await request.json().catch(() => null);
  if (!body || typeof body.profile !== "string" || !body.values || typeof body.values !== "object") {
    return NextResponse.json({ error: "请选择模型并填写配置" }, { status: 400 });
  }
  const pending = saveQueue.then(() => modelSettings(body));
  saveQueue = pending.then(() => undefined, () => undefined);
  const { data, status } = await pending;
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}
