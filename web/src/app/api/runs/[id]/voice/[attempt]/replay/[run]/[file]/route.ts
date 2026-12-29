import fs from "node:fs";
import { Readable } from "node:stream";
import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { cloudMode } from "@/lib/cloud-mode";
import { jobsRoot } from "@/lib/paths";
import { ReplayError, replayAttempt, replayDownload } from "@/lib/voice-replay";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = {params: Promise<{id: string; attempt: string; run: string; file: string}>};

// Keep HTML and its relative ASR CSV link inside the same replay directory.
export async function GET(request: Request, ctx: Context) {
  if (!cloudMode()) return new Response(null, {status:404});
  const rejected = await rejectCloudAdmin(request, new URL(request.url).origin);
  if (rejected) return rejected;
  const {id, attempt, run, file} = await ctx.params;
  try {
    const dir = replayAttempt(jobsRoot(), id, attempt);
    const target = replayDownload(dir, run, file);
    if (!target) return new Response(null, {status:404});
    const html = file === "turns.html";
    const type = html ? "text/html" : file.endsWith(".csv") ? "text/csv" : "application/json";
    return new Response(Readable.toWeb(fs.createReadStream(target)) as ReadableStream, {headers:{
      "Content-Type": type + "; charset=utf-8", "Cache-Control": "private, no-store",
      "Content-Disposition": (html ? "inline" : "attachment") + "; filename*=UTF-8''" + encodeURIComponent(file),
      "Content-Security-Policy": "sandbox allow-downloads; default-src 'none'; style-src 'unsafe-inline'",
      "X-Content-Type-Options": "nosniff",
    }});
  } catch (error) { return new Response(null, {status:error instanceof ReplayError ? error.status : 500}); }
}
