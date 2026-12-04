import { NextResponse } from "next/server";
import { cloudEnvItem, ENV_STEP_ORDER, type EnvStepId } from "@/lib/env-check";
import { execFile, type ExecFileException } from "node:child_process";
import fs from "fs";
import path from "path";
import { repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";
import { cloudMode } from "@/lib/cloud-mode";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function pythonBin(): string {
  return process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
}

export async function GET(req: Request) {
  const url = new URL(req.url);
  const step = (url.searchParams.get("step") || "") as EnvStepId;
  const t0 = Date.now();
  console.log(`[echo-eval][env/step] >>> start step=${step}`);

  const known = ENV_STEP_ORDER.find((s) => s.id === step);
  if (!known) {
    console.log(`[echo-eval][env/step] <<< unknown step=${step}`);
    return NextResponse.json(
      { error: `未知 step，可选: ${ENV_STEP_ORDER.map((s) => s.id).join(",")}` },
      { status: 400 }
    );
  }

  if (cloudMode()) {
    return NextResponse.json({ step, label: known.label, item: cloudEnvItem(known) });
  }
  const root = repoRoot();
  const script = path.join(root, "scripts", "env_doctor.py");
  console.log(`[echo-eval][env/step] repoRoot=${root}`);
  console.log(`[echo-eval][env/step] script=${script} exists=${fs.existsSync(script)}`);
  console.log(`[echo-eval][env/step] python=${pythonBin()} cwd=${process.cwd()}`);

  if (!fs.existsSync(script)) {
    console.log(`[echo-eval][env/step] <<< missing script`);
    return NextResponse.json({
      step,
      label: known.label,
      item: {
        key: step,
        label: known.label,
        ok: false,
        detail: `缺少脚本: ${script}`,
        required: true,
      },
    });
  }

  const timeoutMs = step === "device" ? 12000 : step === "tts" ? 25000 : 10000;
  const args = [script, "--quick", "--step", step];
  console.log(`[echo-eval][env/step] spawn: ${pythonBin()} ${args.join(" ")} timeout=${timeoutMs}ms`);

  const proc = await new Promise<{ error: ExecFileException | null; stdout: string; stderr: string }>((resolve) => {
    execFile(pythonBin(), args, {
      encoding: "utf-8",
      cwd: root,
      env: pythonChildEnv(),
      timeout: timeoutMs,
      signal: req.signal,
      windowsHide: true,
    }, (error, stdout, stderr) => resolve({ error, stdout, stderr }));
  });
  if (req.signal.aborted) return new Response(null, { status: 499 });

  console.log(
    `[echo-eval][env/step] spawn done status=${proc.error?.code ?? 0} signal=${proc.error?.signal || ""} error=${proc.error?.message || ""} elapsed=${Date.now() - t0}ms`
  );
  if (proc.stdout) console.log(`[echo-eval][env/step] stdout: ${proc.stdout.trim().slice(0, 500)}`);
  if (proc.stderr) console.log(`[echo-eval][env/step] stderr: ${proc.stderr.trim().slice(0, 500)}`);

  // A failed check can exit nonzero after emitting a valid result.
  if (proc.error && typeof proc.error.code !== "number") {
    const err = proc.error;
    const detail =
      err.killed && err.signal === "SIGTERM"
        ? `检查超时（>${timeoutMs / 1000}s）`
        : `${err.message}. 请确认已安装 Python，且可执行: ${pythonBin()} ${script}`;
    console.log(`[echo-eval][env/step] <<< spawn error: ${detail}`);
    return NextResponse.json({
      step,
      label: known.label,
      item: {
        key: step,
        label: known.label,
        ok: false,
        detail,
        required: !["audio", "tts", "vl", "mos"].includes(step),
      },
    });
  }

  const stdout = (proc.stdout || "").trim();
  const stderr = (proc.stderr || "").trim();
  if (!stdout) {
    const detail =
      stderr ||
      `python 无输出 (exit=${proc.error?.code ?? 0}). 命令: ${pythonBin()} ${script} --quick --step ${step}`;
    console.log(`[echo-eval][env/step] <<< empty stdout: ${detail}`);
    return NextResponse.json({
      step,
      label: known.label,
      item: {
        key: step,
        label: known.label,
        ok: false,
        detail,
        required: true,
      },
    });
  }

  try {
    const line = stdout.split(/\r?\n/).filter(Boolean).pop() || "{}";
    const parsed = JSON.parse(line) as {
      items?: { key: string; label: string; ok: boolean; detail: string; required: boolean }[];
      serial?: string;
    };
    const item = parsed.items?.[0] || {
      key: step,
      label: known.label,
      ok: false,
      detail: "无检查结果",
      required: true,
    };
    console.log(
      `[echo-eval][env/step] <<< ok=${item.ok} key=${item.key} detail=${String(item.detail).slice(0, 120)}`
    );
    return NextResponse.json({
      step,
      label: known.label,
      serial: parsed.serial,
      item,
    });
  } catch (e) {
    console.log(`[echo-eval][env/step] <<< parse error: ${String(e)}`);
    return NextResponse.json({
      step,
      label: known.label,
      item: {
        key: step,
        label: known.label,
        ok: false,
        detail: `解析失败: ${String(e)}; out=${stdout.slice(0, 180)}`,
        required: true,
      },
    });
  }
}
