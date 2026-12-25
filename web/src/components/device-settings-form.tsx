"use client";

import { type FormEvent, useEffect, useState } from "react";
import { AudioLines, FileCog, ListChecks, Mic, Save, SlidersHorizontal, Speaker, TabletSmartphone, Timer, Video, Volume2, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

type Value = string | number | boolean | string[] | Record<string, number> | null;
type Settings = Record<string, Record<string, Value>>;
type Draft = Record<string, Record<string, string | boolean>>;
type DeviceSettings = {
  base_path: string;
  override_path: string;
  has_overrides: boolean;
  values: Settings;
};

const sections: { key: string; title: string; icon: LucideIcon; labels: Record<string, string> }[] = [
  { key: "adb", title: "S50 设备连接", icon: TabletSmartphone, labels: {
    host: "S50 IP 地址", port: "ADB 端口", serial: "设备序列号",
    adb_path: "ADB 路径", connect_timeout_sec: "连接超时（秒）",
  } },
  { key: "capture", title: "录屏与抽帧", icon: Video, labels: {
    backend: "录屏方式", duration_sec: "单次录屏时长（秒）", fps: "抽帧帧率（帧/秒）",
    judge_frame_change_threshold_pct: "送模画面变化阈值（%）",
    remote_dir: "设备端录屏目录", remote_filename: "设备端录屏文件名", local_dir: "本机产物目录",
    ffmpeg_path: "FFmpeg 路径", scrcpy_path: "scrcpy 路径", scrcpy_max_size: "scrcpy 视频最长边（像素）",
    scrcpy_video_bit_rate: "scrcpy 视频码率", scrcpy_audio_codec: "scrcpy 音频编码格式",
    scrcpy_audio_encoder: "scrcpy 音频编码器", scrcpy_require_audio: "要求录制音轨",
    scrcpy_extra_args: "scrcpy 附加参数（每行一项）",
  } },
  { key: "tts", title: "TTS 与语音库", icon: Speaker, labels: {
    backend: "TTS 后端", voice: "音色", rate: "语速调整", lookup_dir: "文件模式音频目录",
    fallback_sapi: "Edge TTS 失败时回退到 SAPI", library_dir: "预合成语音库目录", prefer_library: "优先使用预合成语音库",
  } },
  { key: "run", title: "用例执行与唤醒", icon: SlidersHorizontal, labels: {
    step_wait_sec: "每条语料的默认等待（秒）", head_delay_sec: "开录后等待（秒）", tail_sec: "观察结束后额外录制（秒）",
    return_home_after_case: "用例结束后返回桌面", return_home_wait_sec: "返回桌面后等待（秒）",
    judge_async: "后台并行判分", judge_parallel: "判分并发数", wake_enabled: "用例开始前唤醒",
    wake_text: "唤醒词", wake_wait_sec: "唤醒后等待（秒）", skip_launch_ads: "尝试跳过开屏广告",
    use_text_interface: "默认使用 S50 文字接口（ADB）",
    mute_after_case: "默认在用例结束后将音量设为 0",
  } },
  { key: "precondition", title: "预置条件", icon: ListChecks, labels: {
    enabled: "执行预置条件", coverage_check: "开测前检查校准覆盖", verify_after_replay: "回放后复核",
    max_retries: "最大重试次数", step_settle_sec: "每步默认等待（秒）",
    step_settle_overrides: "指定步骤等待时间（JSON）", cache_dir: "校准缓存目录", packages_path: "App 包名配置路径",
  } },
  { key: "asr", title: "ASR 识别评判", icon: Mic, labels: {
    enabled: "启用 ASR 评判", capture_mode: "截图采集方式", interval_sec: "采图间隔（秒）",
    window_sec: "采图窗口（秒）", early_stop: "允许提前停止采图", early_stop_stable_frames: "提前停止所需稳定帧数",
    bottom_band_ratio: "底部识别区域高度占比", ignore_texts: "忽略的提示文本（每行一条）",
  } },
  { key: "latency", title: "端到端时延", icon: Timer, labels: {
    enabled: "启用时延统计", fps: "图像分析帧率（帧/秒）", window_sec: "指令执行等待窗口（秒）",
    bottom_band_ratio: "图像分析忽略的底部占比", change_threshold: "图像分析画面变化阈值",
  } },
  { key: "mos", title: "音质 MOS", icon: AudioLines, labels: {
    enabled: "启用 MOS 评判", source: "音频来源", window_sec: "采音窗口（秒）", sample_rate: "采样率（Hz）",
    min_speech_sec: "最短有效语音（秒）", ignore_non_speech: "忽略非语音音频",
    input_format: "主机录音输入格式", input_device: "主机录音设备",
  } },
  { key: "stimulus", title: "录屏调试音频", icon: Volume2, labels: {
    enabled: "录屏调试时播放音频", type: "音频类型", path: "音频文件路径",
    play_device: "播放设备", start_delay_sec: "开录后播放延迟（秒）",
  } },
];

const options: Record<string, Record<string, string>> = {
  "capture.backend": { scrcpy: "scrcpy（支持录制音频）", screenrecord: "ADB screenrecord（仅画面）" },
  "tts.backend": { edge: "Edge TTS", sapi: "Windows SAPI", file: "本地文件" },
  "asr.capture_mode": { offline: "录屏抽帧", live: "实时截屏", hybrid: "实时截屏与录屏补帧" },
  "mos.source": { video: "从录屏提取", host_mic: "主机麦克风", auto: "自动选择" },
  "stimulus.type": { audio_file: "音频文件" },
  "stimulus.play_device": { host: "电脑外放" },
};

const hints: Record<string, string> = {
  "adb.serial": "选填。填写后优先使用序列号。",
  "adb.adb_path": "留空时从 PATH 查找。",
  "capture.fps": "设为 0 时关闭 GUI 抽帧。",
  "capture.judge_frame_change_threshold_pct": "仅用于 GUI 模型选帧。按局部 RGB 平均变化率计算，范围 0–100，设为 0 时使用原有送模规则。",
  "tts.rate": "Edge TTS 的 0 为原速，-2.5 对应 0.75 倍。SAPI 按整数档执行。修改后可强制重合成已有库音频。",
  "precondition.step_settle_overrides": "使用步骤文案作为键，值为等待秒数。",
  "asr.ignore_texts": "留空时恢复默认提示文本。",
};

const controlClass = "w-full rounded-md border border-input bg-card px-3 py-2 text-sm focus-visible:border-primary/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/20";

function displayValue(value: Value): string | boolean {
  if (typeof value === "boolean") return value;
  if (Array.isArray(value)) return value.join("\n");
  if (value && typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value ?? "");
}

function parseValue(input: string | boolean, previous: Value, field: string): Value {
  if (typeof input === "boolean") return input;
  if (field === "adb.serial") return input.trim() || null;
  if (typeof previous === "number") {
    const number = Number(input);
    if (!input.trim() || !Number.isFinite(number)) throw new Error(`${field} 须为数字`);
    return number;
  }
  if (Array.isArray(previous)) return input.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  if (previous && typeof previous === "object") {
    try {
      const value = JSON.parse(input || "{}") as Value;
      if (value && typeof value === "object" && !Array.isArray(value)) return value;
    } catch {
      // Use the same message for invalid JSON and values other than a mapping.
    }
    throw new Error(`${field} 须为 JSON 对象`);
  }
  return input;
}

export function DeviceSettingsForm({ cloud }: { cloud: boolean }) {
  const visibleSections = cloud ? sections.filter(({ key }) => key !== "adb") : sections;
  const [data, setData] = useState<DeviceSettings | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [activeSection, setActiveSection] = useState(visibleSections[0].key);

  useEffect(() => {
    async function load() {
      try {
        const response = await fetch("/api/config/device", { cache: "no-store" });
        const settings = await response.json();
        if (!response.ok) throw new Error(settings.error || "读取设备配置失败");
        setData(settings);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
    void load();
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data) return;
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const changes: Settings = {};
      for (const [section, fields] of Object.entries(draft)) {
        for (const [key, input] of Object.entries(fields)) {
          const previous = data.values[section][key];
          if (input === displayValue(previous)) continue;
          (changes[section] ??= {})[key] = parseValue(input, previous, `${section}.${key}`);
        }
      }
      if (!Object.keys(changes).length) {
        setDraft({});
        return;
      }
      const response = await fetch("/api/config/device", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes),
      });
      const settings = await response.json();
      if (!response.ok) throw new Error(settings.error || "保存设备配置失败");
      setData(settings);
      setDraft({});
      setMessage("已保存，新启动的任务将使用更新后的默认值。");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  if (!data) return error
    ? <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</p>
    : <Card><p role="status" className="p-5 text-sm text-muted-foreground">加载设备配置…</p></Card>;

  const section = visibleSections.find(({ key }) => key === activeSection) ?? visibleSections[0];
  const SectionIcon = section.icon;

  return (
    <form onSubmit={save} noValidate className="space-y-5">
      <div className="grid items-start gap-5 xl:grid-cols-[13.5rem_minmax(0,1fr)]">
        <Card>
          <div className="border-b px-4 py-3 text-sm font-semibold">配置分组</div>
          <div className="flex flex-wrap gap-1 p-2 xl:flex-col" role="group" aria-label="设备配置分组">
            {visibleSections.map(({ key, title, icon: Icon }) => (
              <button
                key={key}
                type="button"
                aria-pressed={key === section.key}
                className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-primary/10 aria-pressed:font-semibold aria-pressed:text-primary xl:w-full"
                onClick={() => setActiveSection(key)}
              >
                <Icon aria-hidden="true" className="size-4 shrink-0" />{title}
              </button>
            ))}
          </div>
        </Card>
        <Card>
          <div className="border-b px-5 py-4">
            <h2 className="flex items-center gap-2 text-base font-semibold"><SectionIcon aria-hidden="true" className="size-4 text-primary" />{section.title}</h2>
          </div>
          <fieldset disabled={saving} className="grid min-w-0 gap-4 p-5 md:grid-cols-2">
            {Object.entries(data.values[section.key] ?? {}).map(([key, original]) => {
              const field = `${section.key}.${key}`;
              const value = draft[section.key]?.[key] ?? displayValue(original);
              const label = section.labels[key] || key;
              const update = (next: string | boolean) => {
                setMessage("");
                setDraft((old) => ({ ...old, [section.key]: { ...old[section.key], [key]: next } }));
              };
              if (typeof value === "boolean") {
                return (
                  <label key={key} className="flex min-h-11 cursor-pointer items-center justify-between gap-3 rounded-lg border bg-secondary/30 px-3 py-2 text-sm font-medium">
                    <span>{label}</span>
                    <span className="relative shrink-0">
                      <input type="checkbox" checked={value} onChange={(event) => update(event.target.checked)} className="peer sr-only" />
                      <span aria-hidden="true" className="block h-5 w-9 rounded-full bg-slate-300 transition-colors after:absolute after:left-0.5 after:top-0.5 after:size-4 after:rounded-full after:bg-white after:shadow-sm after:transition-transform peer-checked:bg-primary peer-checked:after:translate-x-4 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-2 peer-disabled:opacity-60" />
                    </span>
                  </label>
                );
              }
              const choices = options[field];
              const multiline = original !== null && typeof original === "object";
              return (
                <label key={key} className={`block min-w-0 space-y-1.5 text-sm ${multiline ? "md:col-span-2" : ""}`}>
                  <span className="font-medium">{label}</span>
                  {choices ? (
                    <select className={`${controlClass} h-10`} value={value} onChange={(event) => update(event.target.value)}>
                      {!(value in choices) && <option value={value}>{value}</option>}
                      {Object.entries(choices).map(([option, name]) => <option key={option} value={option}>{name}</option>)}
                    </select>
                  ) : multiline ? (
                    <textarea className={`${controlClass} resize-y font-mono`} rows={3} value={value} spellCheck={false} onChange={(event) => update(event.target.value)} />
                  ) : (
                    <Input type={typeof original === "number" ? "number" : "text"} step="any" value={value}
                      autoComplete="off" onChange={(event) => update(event.target.value)} />
                  )}
                  {hints[field] && <span className="block text-xs text-muted-foreground">{hints[field]}</span>}
                </label>
              );
            })}
          </fieldset>
        </Card>
      </div>
      {error && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</p>}
      {message && <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{message}</p>}
      <Card className="flex flex-wrap items-center justify-between gap-4 px-5 py-4">
        <div className="min-w-0 space-y-1 break-all text-xs text-muted-foreground">
          <p className="mb-2 flex items-center gap-2 text-sm font-medium text-foreground"><FileCog aria-hidden="true" className="size-4 text-muted-foreground" />配置来源</p>
          <p>默认配置 <span className="font-mono">{data.base_path}</span></p>
          {data.has_overrides && <p>网页覆盖 <span className="font-mono">{data.override_path}</span></p>}
        </div>
        <Button type="submit" disabled={saving || !Object.keys(draft).length}>
          <Save aria-hidden="true" className="size-4" />{saving ? "保存中…" : "保存设备配置"}
        </Button>
      </Card>
    </form>
  );
}
