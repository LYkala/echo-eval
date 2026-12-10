import { spawnSync } from "child_process";
import { beijingIsoTimestamp } from "./beijing-time";
import fs from "fs";
import path from "path";
import { getAgentState } from "./agent-state";
import { cloudMode } from "./cloud-mode";
import { repoRoot } from "./paths";
import { pythonChildEnv } from "./python-env";

export type EnvCheckItem = {
  key: string;
  label: string;
  ok: boolean;
  detail: string;
  required: boolean;
};

export type EnvCheckResult = {
  ok: boolean;
  demoMode: boolean;
  items: EnvCheckItem[];
  serial?: string;
  checkedAt: string;
  error?: string;
};

export type EnvStepId =
  | "config"
  | "python"
  | "adb"
  | "device"
  | "ffmpeg"
  | "audio"
  | "scrcpy"
  | "tts"
  | "vl"
  | "mos";

export const ENV_STEP_ORDER: { id: EnvStepId; label: string }[] = [
  { id: "config", label: "读取设备配置" },
  { id: "python", label: "检查 echo-eval 源码" },
  { id: "adb", label: "检查 ADB" },
  { id: "device", label: "连接设备（短超时）" },
  { id: "ffmpeg", label: "检查 FFmpeg" },
  { id: "audio", label: "检查音频播放" },
  { id: "scrcpy", label: "检查 scrcpy（带声录屏）" },
  { id: "tts", label: "检查 TTS" },
  { id: "vl", label: "检查 VL 配置" },
  { id: "mos", label: "MOS 音源 / 拾音（可选）" },
];

export type EnvProgressEvent =
  | { type: "start"; total: number }
  | { type: "step_start"; step: EnvStepId; label: string; index: number; total: number }
  | { type: "step_done"; step: EnvStepId; label: string; item: EnvCheckItem; index: number; total: number }
  | { type: "done"; result: EnvCheckResult }
  | { type: "error"; message: string };

export function cloudEnvItem({ id, label }: (typeof ENV_STEP_ORDER)[number]): EnvCheckItem {
  const deviceCheck = id === "adb" || id === "device";
  const agent = deviceCheck ? getAgentState() : null;
  return {
    key: id,
    label,
    ok: !deviceCheck || Boolean(agent?.deviceOk),
    required: id === "device",
    detail: deviceCheck ? (agent ? `${agent.agentId} · ${agent.detail}` : "等待现场执行端连接")
      : id === "vl" ? "在云端模型配置中设置，执行判分时验证"
      : id === "config" || id === "python" ? "云端控制台已就绪，设备配置由现场管理"
      : "由现场执行端在用例运行时检查",
  };
}

function pythonBin(): string {
  return process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
}

function runDoctorStep(step: EnvStepId): { item?: EnvCheckItem; serial?: string; error?: string } {
  const root = repoRoot();
  const script = path.join(root, "scripts", "env_doctor.py");
  if (!fs.existsSync(script)) {
    return { error: `缺少脚本: ${script}` };
  }

  // device: connect; tts/edge: network synth; others should be fast
  const timeoutMs = step === "device" ? 12000 : step === "tts" ? 25000 : 8000;
  const proc = spawnSync(pythonBin(), [script, "--quick", "--step", step], {
    encoding: "utf-8",
    cwd: root,
    env: pythonChildEnv(),
    timeout: timeoutMs,
    windowsHide: true,
  });

  if (proc.error) {
    const err = proc.error as NodeJS.ErrnoException;
    if (err.code === "ETIMEDOUT") {
      return {
        item: {
          key: step,
          label: step,
          ok: false,
          detail: `检查超时（>${timeoutMs / 1000}s）`,
          required: !["audio", "tts", "vl"].includes(step),
        },
      };
    }
    return { error: String(proc.error) };
  }

  const stdout = (proc.stdout || "").trim();
  const stderr = (proc.stderr || "").trim();
  if (!stdout) {
    return {
      error: stderr || `python 无输出 (exit=${proc.status})`,
    };
  }

  try {
    const line = stdout.split(/\r?\n/).filter(Boolean).pop() || "{}";
    const parsed = JSON.parse(line) as { items?: EnvCheckItem[]; serial?: string };
    const item = parsed.items?.[0];
    return { item, serial: parsed.serial };
  } catch (e) {
    return {
      error: `解析失败: ${String(e)}; stdout=${stdout.slice(0, 200)}; stderr=${stderr.slice(0, 200)}`,
    };
  }
}

export function* iterEnvCheck(skipAudioStimulus = false): Generator<EnvProgressEvent, void, void> {
  const steps = skipAudioStimulus
    ? ENV_STEP_ORDER.filter(({ id }) => id !== "audio" && id !== "tts")
    : ENV_STEP_ORDER;
  const total = steps.length;
  yield { type: "start", total };
  const items: EnvCheckItem[] = [];
  let serial: string | undefined;
  let fatal: string | undefined;

  for (let i = 0; i < steps.length; i++) {
    const meta = steps[i];
    yield { type: "step_start", step: meta.id, label: meta.label, index: i + 1, total };
    const { item, serial: s, error } = cloudMode() ? { item: cloudEnvItem(meta) } : runDoctorStep(meta.id);
    if (s) serial = s;
    if (error) {
      fatal = error;
      const failed: EnvCheckItem = {
        key: meta.id,
        label: meta.label,
        ok: false,
        detail: error,
        required: true,
      };
      items.push(failed);
      yield {
        type: "step_done",
        step: meta.id,
        label: meta.label,
        item: failed,
        index: i + 1,
        total,
      };
      break;
    }
    if (item) {
      // keep nicer labels from UI order when script label is short
      const normalized = { ...item, label: item.label || meta.label };
      items.push(normalized);
      yield {
        type: "step_done",
        step: meta.id,
        label: meta.label,
        item: normalized,
        index: i + 1,
        total,
      };
    }
  }

  const requiredFail = items.filter((it) => it.required && !it.ok);
  const result: EnvCheckResult = {
    ok: requiredFail.length === 0 && !fatal,
    demoMode: !cloudMode() && requiredFail.length > 0,
    items,
    serial,
    checkedAt: beijingIsoTimestamp(),
    error: fatal,
  };
  yield { type: "done", result };
}

export function runEnvCheck(skipAudioStimulus = false): EnvCheckResult {
  let result: EnvCheckResult | null = null;
  for (const ev of iterEnvCheck(skipAudioStimulus)) {
    if (ev.type === "done") result = ev.result;
    if (ev.type === "error") {
      return {
        ok: false,
        demoMode: true,
        items: [],
        checkedAt: beijingIsoTimestamp(),
        error: ev.message,
      };
    }
  }
  return (
    result || {
      ok: false,
      demoMode: true,
      items: [],
      checkedAt: beijingIsoTimestamp(),
      error: "环境检查未返回结果",
    }
  );
}
