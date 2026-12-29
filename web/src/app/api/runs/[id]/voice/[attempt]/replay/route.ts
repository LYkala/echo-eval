import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { cloudMode } from "@/lib/cloud-mode";
import { jobsRoot, repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";
import { listReplays, ReplayError, replayAttempt, replayMode, startReplay } from "@/lib/voice-replay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = {params: Promise<{id: string; attempt: string}>};

function failure(error: unknown) {
  const known = error instanceof ReplayError;
  return Response.json({error: known ? error.message : "无法处理复算，请检查服务器任务目录和运行环境。"},
    {status: known ? error.status : 500});
}

function authorize(request: Request) {
  if (!cloudMode()) return new Response(null, {status:404});
  return rejectCloudAdmin(request, new URL(request.url).origin);
}

export async function POST(request: Request, ctx: Context) {
  const rejected = await authorize(request);
  if (rejected) return rejected;
  if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json")
    return failure(new ReplayError(415, "只接受 JSON 请求"));
  const input = await request.json().catch(() => null);
  if (!replayMode(input?.mode) || Object.keys(input).length !== 1)
    return failure(new ReplayError(400, "无效的复算请求"));
  const {id, attempt} = await ctx.params;
  try {
    const dir = replayAttempt(jobsRoot(), id, attempt, true);
    const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
    startReplay(dir, input.mode, python, repoRoot(), pythonChildEnv());
    return Response.json(listReplays(dir), {status:202});
  } catch (error) { return failure(error); }
}

export async function GET(request: Request, ctx: Context) {
  const rejected = await authorize(request);
  if (rejected) return rejected;
  const {id, attempt} = await ctx.params;
  try {
    const dir = replayAttempt(jobsRoot(), id, attempt);
    return Response.json(listReplays(dir), {headers:{"Cache-Control":"private, no-store"}});
  } catch (error) { return failure(error); }
}
