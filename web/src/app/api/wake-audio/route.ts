import { beijingIsoTimestamp } from "@/lib/beijing-time";
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";
import { NextResponse } from "next/server";
import { repoRoot, webDataRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const runFile = promisify(execFile);
const ID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const root = () => path.join(webDataRoot(), "wake-audio");

type Recording = { id: string; name: string; duration: number; uploadedAt: string };

export async function GET(request: Request) {
  const id = new URL(request.url).searchParams.get("id");
  if (id) {
    if (!ID.test(id)) return NextResponse.json({ error: "无效的录音 ID" }, { status: 400 });
    try {
      const audio = await fs.readFile(path.join(root(), id, "recording.wav"));
      return new NextResponse(audio, { headers: { "Content-Type": "audio/wav", "Cache-Control": "no-store" } });
    } catch {
      return NextResponse.json({ error: "录音已不存在" }, { status: 404 });
    }
  }
  let ids: string[] = [];
  try {
    ids = await fs.readdir(root());
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const results = await Promise.allSettled(ids.filter((id) => ID.test(id)).map(async (id) => {
    const file = path.join(root(), id);
    await fs.access(path.join(file, "recording.wav"));
    return JSON.parse(await fs.readFile(path.join(file, "meta.json"), "utf8")) as Recording;
  }));
  const items = results.flatMap((item) => item.status === "fulfilled" ? [item.value] : []);
  return NextResponse.json({ items: items.sort((a, b) => Date.parse(b.uploadedAt) - Date.parse(a.uploadedAt)) });
}

export async function POST(request: Request) {
  const form = await request.formData().catch(() => null);
  const file = form?.get("file");
  if (!(file instanceof File) || !file.size || file.size > 20 * 1024 * 1024) {
    return NextResponse.json({ error: "请选择不超过 20 MB 的录音文件" }, { status: 400 });
  }
  if (!/\.(wav|mp3|m4a|aac|ogg|flac|webm)$/i.test(file.name)) {
    return NextResponse.json({ error: "不支持此录音文件格式" }, { status: 400 });
  }
  const id = randomUUID();
  await fs.mkdir(root(), { recursive: true });
  const staging = await fs.mkdtemp(path.join(root(), ".upload-"));
  const source = path.join(staging, "source");
  const destination = path.join(staging, "recording.wav");
  const code = [
    "from pathlib import Path",
    "from sys import argv",
    "from echo_eval.config import load_config",
    "from echo_eval.stimulus.wake_audio import prepare_wake_audio",
    "print(prepare_wake_audio(Path(argv[1]), Path(argv[2]), ffmpeg_path=load_config().capture.ffmpeg_path))",
  ].join("\n");
  try {
    await fs.writeFile(source, Buffer.from(await file.arrayBuffer()));
    const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
    const { stdout } = await runFile(python, ["-B", "-c", code, source, destination], {
      cwd: repoRoot(), env: pythonChildEnv(), timeout: 40_000, windowsHide: true,
    });
    const duration = Number(stdout.trim());
    if (!Number.isFinite(duration) || duration <= 0) throw new Error("无法读取录音时长");
    const item = { id, name: file.name, duration, uploadedAt: beijingIsoTimestamp() };
    await fs.writeFile(path.join(staging, "meta.json"), JSON.stringify(item));
    await fs.unlink(source);
    await fs.rename(staging, path.join(root(), id));
    return NextResponse.json(item, { status: 201 });
  } catch (error) {
    const failure = error as Error & { stderr?: string };
    const detail = failure.stderr?.trim().split("\n").pop() || failure.message;
    return NextResponse.json({ error: detail }, { status: 400 });
  } finally {
    await fs.rm(staging, { recursive: true, force: true });
  }
}

export async function DELETE(request: Request) {
  const id = new URL(request.url).searchParams.get("id") || "";
  if (!ID.test(id)) return NextResponse.json({ error: "无效的录音 ID" }, { status: 400 });
  await fs.rm(path.join(root(), id), { recursive: true, force: true });
  return NextResponse.json({ ok: true });
}
