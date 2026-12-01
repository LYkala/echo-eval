import { NextResponse } from "next/server";
import { runPythonSettings } from "@/lib/python-settings";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const headers = { "Cache-Control": "no-store" };

export async function GET() {
  const { data, status } = await runPythonSettings("echo_eval.device_settings", "设备配置");
  return NextResponse.json(data, { status, headers });
}

let saveQueue = Promise.resolve();
export async function PUT(request: Request) {
  const changes = await request.json().catch(() => null);
  if (!changes || typeof changes !== "object" || Array.isArray(changes)) {
    return NextResponse.json({ error: "请提交设备配置字段" }, { status: 400, headers });
  }
  const pending = saveQueue.then(() => runPythonSettings("echo_eval.device_settings", "设备配置", changes));
  saveQueue = pending.then(() => undefined, () => undefined);
  const { data, status } = await pending;
  return NextResponse.json(data, { status, headers });
}
