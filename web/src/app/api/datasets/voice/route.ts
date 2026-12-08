import fs from "node:fs";
import path from "node:path";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { createHash } from "node:crypto";
import { datasetsRoot, repoRoot } from "@/lib/paths";

export const runtime = "nodejs";
const chunk = 4 * 1024 * 1024;
const limit = 256 * 1024 * 1024;

export async function POST(req: Request) {
  const q = new URL(req.url).searchParams;
  const key = q.get("upload") || "";
  const size = Number(q.get("size")), offset = Number(q.get("offset"));
  const name = q.get("name") || "";
  if (!/^[a-f0-9]{32}$/.test(key) || !Number.isSafeInteger(size) || size < 1 || size > limit ||
      !Number.isSafeInteger(offset) || offset < 0 || offset >= size || offset % chunk ||
      !/^[^/\\\x00-\x1f]{1,160}\.zip$/i.test(name)) return Response.json({error:"无效的语音包上传参数"}, {status:400});
  const id = "voice_" + key;
  const dir = path.join(datasetsRoot(),id);
  const file = path.join(dir,"dataset.zip");
  try {
    const data = Buffer.from(await req.arrayBuffer());
    if (data.length !== Math.min(chunk,size-offset)) throw Error("分块大小不符");
    if (offset === 0) {
      fs.mkdirSync(datasetsRoot(),{recursive:true});
      fs.mkdirSync(dir);
      fs.writeFileSync(file,data,{flag:"wx"});
    } else {
      if (fs.statSync(file).size !== offset || fs.existsSync(path.join(dir,"meta.json"))) throw Error("分块偏移不符");
      fs.appendFileSync(file,data);
    }
    if (size !== offset + data.length) return Response.json({received:offset+data.length});
    try {
      const {stdout} = await promisify(execFile)(process.env.ECHO_EVAL_PYTHON || (process.platform==="win32"?"python":"python3"),
        ["-B","-X","utf8","-m","echo_eval.cases.cloud_voice_dataset",file], {
          cwd:repoRoot(),env:{...process.env,PYTHONPATH:path.join(repoRoot(),"src")},windowsHide:true});
      const digest = createHash("sha256");
      for await (const bytes of fs.createReadStream(file)) digest.update(bytes);
      const meta={id,name,filename:"dataset.zip",storedPath:file,kind:"dialogue-voice",size,sha256:digest.digest("hex"),
        uploadedAt:new Date().toISOString(),...JSON.parse(stdout)};
      fs.writeFileSync(path.join(dir,"meta.tmp"),JSON.stringify(meta));
      fs.renameSync(path.join(dir,"meta.tmp"),path.join(dir,"meta.json"));
      return Response.json(meta);
    } catch (error) {
      fs.rmSync(dir,{recursive:true,force:true});
      throw error;
    }
  } catch(error) {
    return Response.json({error:String(error).slice(-1000)},{status:400});
  }
}
