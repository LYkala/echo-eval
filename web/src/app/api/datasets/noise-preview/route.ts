import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { resolveDownload } from "@/lib/datasets";
import { validNoisePlan } from "@/lib/dialogue-noise";
import { cloudMode } from "@/lib/cloud-mode";
import { repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";

export async function POST(req: Request) {
  const body = await req.json().catch(() => null);
  if (!cloudMode() || !validNoisePlan(body?.plan) || typeof body.datasetId !== "string" ||
      !/^voice_[a-zA-Z0-9_-]{1,74}$/.test(body.datasetId) || typeof body.caseId !== "string" ||
      body.caseId.length > 4096) return Response.json({error: "请检查语音集和混噪设置"}, {status:400});
  try {
    const {meta, absolutePath} = resolveDownload(body.datasetId);
    if (meta.kind !== "dialogue-voice" || meta.id !== body.datasetId) throw Error();
    const {stdout} = await promisify(execFile)(
      process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3"),
      ["-B", "-m", "echo_eval.cases.noise_preview", absolutePath, JSON.stringify(body.plan), body.caseId.replace(/，/g, ",")],
      {cwd: repoRoot(), env: pythonChildEnv(), encoding: "buffer", timeout: 15000, maxBuffer: 16*1024*1024},
    );
    return new Response(new Uint8Array(stdout), {headers: {"Content-Type":"audio/wav","Cache-Control":"private, no-store"}});
  } catch (e) {
    const err = (e as {stderr?: Buffer}).stderr?.toString().trim();
    const error = err?.startsWith("NOISE: ") ? err.slice(7, 140) : "无法生成试听，请检查素材和用例集";
    return Response.json({error}, {status: 422});
  }
}
