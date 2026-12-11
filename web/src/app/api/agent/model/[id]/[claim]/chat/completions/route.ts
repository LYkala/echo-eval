import { spawn } from "node:child_process";
import { NextResponse } from "next/server";
import { authenticateAgentBearer } from "@/lib/cloud-agent-config";
import { isAgentBridgeRequest } from "@/lib/agent-bridge";
import { readJob } from "@/lib/jobs";
import { repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";
import { allowsWakeOnlyModel } from "@/lib/run-wake-check";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const maxBodyBytes = 24 * 1024 * 1024;
const maxAudioBytes = 32 * 1024 * 1024;

export async function POST(req: Request, ctx: { params: Promise<{ id: string; claim: string }> }) {
  if (!isAgentBridgeRequest(req)) return NextResponse.json({ error: "请通过 /ws/agent 连接" }, { status: 426 });
  const { id, claim } = await ctx.params;
  const agentId = authenticateAgentBearer(req);
  if (!agentId || !/^job_[0-9A-Za-z_-]+$/.test(id)) {
    return NextResponse.json({ error: "Agent 认证失败" }, { status: 401 });
  }
  const job = readJob(id, { includeAgentTasks: true });
  if (job?.status !== "running" || job.remote?.agentId !== agentId || job.remote.claimId !== claim || (job.backend === "mock" && !allowsWakeOnlyModel(job))) {
    return NextResponse.json({ error: "任务或模型评判领用无效" }, { status: 409 });
  }
  const reader = req.body?.getReader();
  if (!reader) return NextResponse.json({ error: "缺少模型输入" }, { status: 400 });
  const chunks: Uint8Array[] = [];
  const limit = job.taskType === "dialogue-voice" ? maxAudioBytes : maxBodyBytes;
  let size = 0;
  for (;;) {
    const next = await reader.read();
    if (next.done) break;
    size += next.value.length;
    if (size > limit) {
      void reader.cancel();
      return NextResponse.json({ error: "模型输入超过大小限制" }, { status: 413 });
    }
    chunks.push(next.value);
  }
  let messages: unknown;
  let profile = "vl_eval";
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    messages = body.messages;
    if (body.profile === "audio_mos" || body.profile === "wake") profile = body.profile;
  } catch { /* error below */ }
  if (profile !== "audio_mos" && size > maxBodyBytes)
    return NextResponse.json({ error: "模型输入超过 24 MiB" }, { status: 413 });
  if (job.backend === "mock" && profile !== "wake") {
    return NextResponse.json({ error: "此任务仅启用唤醒确认模型" }, { status: 409 });
  }
  if (profile === "wake") profile = "vl_eval";
  if (profile === "audio_mos" && job.taskType !== "dialogue-voice")
    return NextResponse.json({error:"音频评分需要主对话任务"}, {status:400});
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
        try {
          const result = JSON.parse(output);
          if (profile === "audio_mos" && Number.isInteger(result?.audioError)) {
            const status = result.audioError >= 400 && result.audioError <= 599 ? result.audioError : 502;
            return resolve(NextResponse.json({ error: "音频模型请求失败", upstreamStatus: status }, { status }));
          }
          return resolve(NextResponse.json(result));
        } catch { /* error below */ }
      }
      resolve(NextResponse.json({ error: "云端模型评判失败，请核对系统模型配置" }, { status: 502 }));
    });
    child.stdin.end(JSON.stringify({ messages, profile, agentTask: job.taskType === "agent-task" }));
  });
}
