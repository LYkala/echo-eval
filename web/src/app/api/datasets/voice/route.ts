import fs from "node:fs";
import path from "node:path";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { createHash } from "node:crypto";
import { beijingIsoTimestamp } from "@/lib/beijing-time";
import { writeDatasetMeta, type DatasetMeta } from "@/lib/datasets";
import { isEvaluationLabel } from "@/lib/evaluation-label";
import { datasetsRoot, repoRoot } from "@/lib/paths";

export const runtime = "nodejs";
const chunk = 4 * 1024 * 1024;
const limit = 256 * 1024 * 1024;

export async function POST(req: Request) {
  const q = new URL(req.url).searchParams;
  const key = q.get("upload") || "";
  const size = Number(q.get("size")), offset = Number(q.get("offset"));
  const name = q.get("name") || "";
  const labels = q.getAll("label");
  const label = labels[0] ?? "dialogue-voice";
  if (labels.length > 1 || !isEvaluationLabel(label)) {
    return Response.json({ error: "无效的评测集标签" }, { status: 400 });
  }
  if (!/^[a-f0-9]{32}$/.test(key) || !Number.isSafeInteger(size) || size < 1 || size > limit ||
      !Number.isSafeInteger(offset) || offset < 0 || offset >= size || offset % chunk ||
      !/^[^/\\\x00-\x1f]{1,160}\.zip$/i.test(name)) return Response.json({error:"无效的语音包上传参数"}, {status:400});
  const id = "voice_" + key;
  const dir = path.join(datasetsRoot(),id);
  const file = path.join(dir,"dataset.zip");
  const uploadFile = path.join(dir, "upload.json");
  const upload = { size, name, label };
  try {
    const data = Buffer.from(await req.arrayBuffer());
    if (data.length !== Math.min(chunk,size-offset)) throw Error("分块大小不符");
    if (offset === 0) {
      fs.mkdirSync(datasetsRoot(),{recursive:true});
      fs.mkdirSync(dir);
      try {
        fs.writeFileSync(uploadFile, JSON.stringify(upload), { flag: "wx" });
        fs.writeFileSync(file, data, { flag: "wx" });
      } catch (error) {
        fs.rmSync(dir, { recursive: true, force: true });
        throw error;
      }
    } else {
      if (fs.statSync(file).size !== offset || fs.existsSync(path.join(dir,"meta.json"))) throw Error("分块偏移不符");
      if (fs.existsSync(uploadFile)) {
        const previous = JSON.parse(fs.readFileSync(uploadFile, "utf8")) as Partial<typeof upload>;
        if (previous.label !== label) throw Error("分块标签与首次上传不一致");
        if (previous.name !== name || previous.size !== size) throw Error("文件名或文件大小与首次上传不一致");
      } else {
        // Older server versions did not record metadata until the last chunk.
        if (label !== "dialogue-voice") throw Error("旧上传任务请使用主对话标签或重新上传");
        fs.writeFileSync(uploadFile, JSON.stringify(upload), { flag: "wx" });
      }
      fs.appendFileSync(file, data);
    }
    if (size !== offset + data.length) return Response.json({received:offset+data.length});
    try {
      const {stdout} = await promisify(execFile)(process.env.ECHO_EVAL_PYTHON || (process.platform==="win32"?"python":"python3"),
        ["-B","-X","utf8","-m","echo_eval.cases.cloud_voice_dataset",file], {
          cwd:repoRoot(),env:{...process.env,PYTHONPATH:path.join(repoRoot(),"src")},windowsHide:true});
      const digest = createHash("sha256");
      for await (const bytes of fs.createReadStream(file)) digest.update(bytes);
      const { caseCount, roundCount, audioCount } = JSON.parse(stdout);
      const meta: DatasetMeta = {
        id, name, filename: "dataset.zip", storedPath: file, kind: "dialogue-voice", label, size,
        sha256: digest.digest("hex"), uploadedAt: beijingIsoTimestamp(), caseCount, roundCount, audioCount,
      };
      writeDatasetMeta(dir, meta);
      try { fs.rmSync(uploadFile, { force: true }); } catch { /* An already completed upload cannot resume. */ }
      return Response.json(meta);
    } catch (error) {
      fs.rmSync(dir,{recursive:true,force:true});
      throw error;
    }
  } catch(error) {
    return Response.json({error:String(error).slice(-1000)},{status:400});
  }
}
