import Link from "next/link";
import { redirect } from "next/navigation";
import { cloudMode } from "@/lib/cloud-mode";
import { spawnSync } from "child_process";
import fs from "fs";
import path from "path";
import { Activity, ArrowLeft, CircleCheck, CircleX, Play, Server, Terminal } from "lucide-react";
import { PageHeading } from "@/components/page-heading";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { beijingIsoTimestamp, formatBeijingLog, formatBeijingTime } from "@/lib/beijing-time";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const STEPS = [
  "config",
  "python",
  "adb",
  "device",
  "ffmpeg",
  "audio",
  "tts",
  "vl",
] as const;

const stepLabels: Record<(typeof STEPS)[number], string> = {
  config: "设备配置",
  python: "Python",
  adb: "ADB 工具",
  device: "S50 连接",
  ffmpeg: "FFmpeg",
  audio: "本机音频",
  tts: "语音合成",
  vl: "模型配置",
};

function repoRoot(): string {
  if (process.env.ECHO_EVAL_ROOT) return path.resolve(process.env.ECHO_EVAL_ROOT);
  const candidates = [path.resolve(process.cwd(), ".."), process.cwd()];
  for (const c of candidates) {
    if (fs.existsSync(path.join(c, "src", "echo_eval")) && fs.existsSync(path.join(c, "web"))) {
      return c;
    }
  }
  return path.resolve(process.cwd(), "..");
}

function pythonBin(): string {
  return process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
}

function runStep(step: string) {
  const root = repoRoot();
  const script = path.join(root, "scripts", "env_doctor.py");
  console.log(`[echo-eval][check-page] step=${step} root=${root}`);
  if (!fs.existsSync(script)) {
    return {
      ok: false,
      detail: `缺少脚本 ${script}`,
      raw: "",
    };
  }
  const proc = spawnSync(pythonBin(), [script, "--quick", "--step", step], {
    encoding: "utf-8",
    cwd: root,
    env: {
      ...process.env,
      PYTHONPATH: path.join(root, "src"),
      PYTHONUNBUFFERED: "1",
      PYTHONIOENCODING: "utf-8",
      PYTHONUTF8: "1",
    },
    timeout: step === "device" ? 12000 : 10000,
    windowsHide: true,
  });
  const stdout = (proc.stdout || "").trim();
  const stderr = (proc.stderr || "").trim();
  console.log(`[echo-eval][check-page] status=${proc.status} stderr=${stderr.slice(0, 200)}`);
  if (proc.error || !stdout) {
    return {
      ok: false,
      detail: String(proc.error || stderr || `无输出 exit=${proc.status}`),
      raw: stdout,
    };
  }
  try {
    const line = stdout.split(/\r?\n/).filter(Boolean).pop() || "{}";
    const parsed = JSON.parse(line) as {
      items?: { ok: boolean; label: string; detail: string }[];
    };
    const item = parsed.items?.[0];
    return {
      ok: Boolean(item?.ok),
      detail: item ? `${item.label}: ${item.detail}` : "无 item",
      raw: line,
    };
  } catch (e) {
    return { ok: false, detail: `解析失败 ${String(e)}`, raw: stdout };
  }
}

export default async function CheckPage({
  searchParams,
}: {
  searchParams: Promise<{ run?: string }>;
}) {
  if (cloudMode()) redirect("/env");
  const sp = await searchParams;
  const shouldRun = sp.run === "1";
  const results = shouldRun
    ? STEPS.map((step) => {
        const r = runStep(step);
        return { step, ...r };
      })
    : [];

  const ping = {
    time: beijingIsoTimestamp(),
    cwd: process.cwd(),
    root: repoRoot(),
    platform: process.platform,
    node: process.version,
    hasScript: fs.existsSync(path.join(repoRoot(), "scripts", "env_doctor.py")),
  };
  const passedCount = results.filter((result) => result.ok).length;

  return (
    <div className="mx-auto max-w-6xl animate-rise space-y-6">
      <PageHeading
        icon={Activity}
        title="无脚本环境检查"
        description="页面一直在加载脚本时，可以在这里直接运行服务端检查。"
        actions={(
          <>
            <Button asChild variant="outline"><Link href="/"><ArrowLeft className="size-4" aria-hidden="true" />返回工作台</Link></Button>
            <form method="GET" action="/check">
              <input type="hidden" name="run" value="1" />
              <Button type="submit"><Play className="size-4" aria-hidden="true" />{shouldRun ? "重新检查" : "开始检查"}</Button>
            </form>
          </>
        )}
      />

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <section aria-labelledby="diagnostic-results" className="min-w-0 overflow-hidden rounded-2xl border bg-card shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3 sm:px-5 sm:py-4">
            <h2 id="diagnostic-results" className="flex items-center gap-2.5 text-lg font-bold">
              <Activity className="size-4 text-primary" aria-hidden="true" />检查结果
            </h2>
            {shouldRun ? <Badge variant={passedCount === results.length ? "pass" : "secondary"}>通过 {passedCount} / {results.length}</Badge> : null}
          </div>
          {shouldRun ? (
            <ul className="divide-y">
              {results.map((r) => (
                <li key={r.step} className="px-4 py-3.5 text-sm sm:px-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {r.ok ? <CircleCheck className="size-4 text-emerald-700" aria-hidden="true" /> : <CircleX className="size-4 text-destructive" aria-hidden="true" />}
                      <span className="font-semibold">{stepLabels[r.step]}</span>
                      <code className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">{r.step}</code>
                    </div>
                    <Badge variant={r.ok ? "pass" : "fail"}>{r.ok ? "通过" : "失败"}</Badge>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">{formatBeijingLog(r.detail)}</p>
                </li>
              ))}
            </ul>
          ) : (
            <div className="space-y-4 px-4 py-5 sm:p-5">
              <p className="text-sm leading-relaxed text-muted-foreground">运行后，此处会显示各项结果。也可以在终端查看 <code className="break-all rounded bg-muted px-1.5 py-0.5 text-xs">[echo-eval][check-page]</code> 日志。</p>
              <ul className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4">
                {STEPS.map((step) => (
                  <li key={step} className="rounded-lg border bg-secondary/25 px-2.5 py-2 text-xs font-medium text-muted-foreground">{stepLabels[step]}</li>
                ))}
              </ul>
            </div>
          )}
        </section>

        <div className="min-w-0 space-y-5">
          <section aria-labelledby="server-status" className="rounded-2xl border bg-card shadow-sm">
            <h2 id="server-status" className="flex items-center gap-2.5 border-b px-4 py-3 text-lg font-bold sm:px-5 sm:py-4">
              <Server className="size-4 text-primary" aria-hidden="true" />服务端状态
            </h2>
            <dl className="divide-y px-4 text-sm sm:px-5 [&>div]:grid [&>div]:grid-cols-[6rem_minmax(0,1fr)] [&>div]:gap-2 [&>div]:py-2.5 [&_dt]:text-muted-foreground [&_dd]:[overflow-wrap:anywhere]">
              <div><dt>服务时间（北京时间）</dt><dd><time dateTime={ping.time}>{formatBeijingTime(ping.time, { milliseconds: true })}</time></dd></div>
              <div><dt>运行平台</dt><dd className="font-mono text-xs">{ping.platform} · Node.js {ping.node}</dd></div>
              <div><dt>项目目录</dt><dd className="font-mono text-xs">{ping.root}</dd></div>
              <div><dt>工作目录</dt><dd className="font-mono text-xs">{ping.cwd}</dd></div>
              <div><dt>检查脚本</dt><dd><Badge variant={ping.hasScript ? "pass" : "fail"}>{ping.hasScript ? "已找到" : "缺失"}</Badge></dd></div>
            </dl>
          </section>

          <section aria-labelledby="diagnostic-commands" className="min-w-0 overflow-hidden rounded-2xl border bg-card shadow-sm">
            <h2 id="diagnostic-commands" className="flex items-center gap-2.5 border-b px-4 py-3 text-lg font-bold sm:px-5 sm:py-4">
              <Terminal className="size-4 text-primary" aria-hidden="true" />Bash 手动命令
            </h2>
            <pre className="m-3 overflow-auto rounded-xl bg-slate-900 p-3 text-xs leading-6 text-slate-100 sm:m-4"><code>{`curl http://127.0.0.1:59372/api/ping
curl "http://127.0.0.1:59372/api/env/step?step=config"
cd .. && python scripts/env_doctor.py --quick --step adb`}</code></pre>
          </section>
        </div>
      </div>
    </div>
  );
}
