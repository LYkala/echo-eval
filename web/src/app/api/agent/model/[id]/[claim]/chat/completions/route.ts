import { spawn } from "node:child_process";
import { createHash, timingSafeEqual } from "node:crypto";
import { NextResponse } from "next/server";
import { cloudMode } from "@/lib/cloud-mode";
import { readJob } from "@/lib/jobs";
import { repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const digest = (value: string) => createHash("sha256").update(value).digest();
const maxBodyBytes = 24 * 1024 * 1024;

export async function POST(req: Request, ctx: { params: Promise<{ id: string; claim: string }> }) {
  const { id, claim } = await ctx.params;
  const token = process.env.ECHO_EVAL_AGENT_TOKEN || "";
  if (!cloudMode() || token.length < 32 || !/^job_[0-9A-Za-z_-]+$/.test(id)
    || !timingSafeEqual(digest(req.headers.get("authorization") || ""), digest(`Bearer ${token}`))) {
    return NextResponse.json({ error: "Agent 认证失败" }, { status: 401 });
  }
  const job = readJob(id);
  if (job?.status !== "running" || job.remote?.claimId !== claim || job.backend === "mock") {
    return NextResponse.json({ error: "任务或模型评判领用无效" }, { status: 409 });
  }
  const reader = req.body?.getReader();
  if (!reader) return NextResponse.json({ error: "缺少模型输入" }, { status: 400 });
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const next = await reader.read();
    if (next.done) break;
    size += next.value.length;
    if (size > maxBodyBytes) {
      void reader.cancel();
      return NextResponse.json({ error: "模型输入超过 24 MiB" }, { status: 413 });
    }
    chunks.push(next.value);
  }
  let messages: unknown;
  try { messages = JSON.parse(Buffer.concat(chunks).toString("utf8")).messages; } catch { /* error below */ }
  if (!Array.isArray(messages) || !messages.length) {
    return NextResponse.json({ error: "模型输入格式无效" }, { status: 400 });
  }

  return new Promise<NextResponse>((resolve) => {
    const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
    const child = spawn(python, ["-B", "-m", "echo_eval.cloud_model_relay"], {
      cwd: repoRoot(), windowsHide: true, env: pythonChildEnv(), stdio: ["pipe", "pipe", "ignore"],
    });
    let output = "";
    const timeout = setTimeout(() => {
      child.kill();
      resolve(NextResponse.json({ error: "云端模型调用超时" }, { status: 504 }));
    }, 125_000);
    child.stdout.setEncoding("utf8").on("data", (chunk: string) => {
      output += chunk;
      if (output.length > 4 * 1024 * 1024) child.kill();
    });
    child.on("error", () => {
      clearTimeout(timeout);
      resolve(NextResponse.json({ error: "无法启动云端模型服务" }, { status: 502 }));
    });
    child.stdin.on("error", () => {});
    child.on("close", (code) => {
      clearTimeout(timeout);
      if (code === 0) {
        try { return resolve(NextResponse.json(JSON.parse(output))); } catch { /* error below */ }
      }
      resolve(NextResponse.json({ error: "云端模型评判失败，请核对系统模型配置" }, { status: 502 }));
    });
    child.stdin.end(JSON.stringify({ messages }));
  });
}
