import fs from "node:fs";
import path from "node:path";
import { Readable } from "node:stream";
import { voiceAttempt, voiceCaseDir, voiceReports } from "@/lib/cloud-voice-reports";

export const dynamic = "force-dynamic";
export async function GET(req:Request, ctx:{params:Promise<{id:string;attempt:string;file:string}>}) {
  const {id,attempt,file}=await ctx.params;
  const dir=voiceAttempt(id,attempt);
  if(!dir) return new Response(null,{status:404});
  const q=new URL(req.url).searchParams;
  let target:string;
  if(file==="microphone.wav" && q.get("case") && q.get("case")!.length<=250 && /^(?:|turn-\d+)$/.test(q.get("turn")||"")) {
    target=path.join(voiceCaseDir(dir,q.get("case")!),q.get("turn")||"","steps",file);
  } else if(Object.hasOwn(voiceReports,file)) {
    target=path.join(dir,"batch",voiceReports[file]);
  } else return new Response(null,{status:404});
  const stat=await fs.promises.stat(target).catch(()=>null);
  if(!stat?.isFile()) return new Response(null,{status:404});
  const audio=file==="microphone.wav", html=file==="turns.html";
  return new Response(Readable.toWeb(fs.createReadStream(target)) as ReadableStream,{headers:{
    "Content-Type":audio?"audio/wav":html?"text/html; charset=utf-8":"text/csv; charset=utf-8",
    "Content-Length":String(stat.size),"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
    "Content-Disposition":(audio||html?"inline":"attachment")+"; filename*=UTF-8''"+encodeURIComponent(file),
    "Content-Security-Policy":"sandbox allow-downloads; default-src 'none'; style-src 'unsafe-inline'",
  }});
}
