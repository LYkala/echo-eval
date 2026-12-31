"use client";

import { useEffect, useState } from "react";
import { formatBeijingTime } from "@/lib/beijing-time";
import type { Replay, ReplayMode } from "@/lib/voice-replay";
import { Button } from "@/components/ui/button";
import { VoicePlatformHealth } from "./voice-platform-health";
import { VoiceSegmentMos } from "./voice-segment-mos";
import { VoiceSupplementary } from "./voice-supplementary";
import { VoiceRecordingSummary } from "./voice-recording-summary";
import { VoiceMetricProgress } from "./voice-metric-progress";

const modes = {offline:"离线复算", missing:"补算缺失指标", full:"重新评分"} as const;
const descriptions = {
  offline:"重算录音时延和规则指标，沿用已有模型成绩，不调用外部模型。",
  missing:"保留可复用的模型成绩，补评缺失项。将向服务器配置的评分模型发送必要的音频和文本，片段 MOS 和单项重试也可能计费。",
  full:"重新计算全部可评项。将向服务器配置的评分模型发送必要的音频和文本，片段 MOS 和单项重试也可能计费。",
};

function Report({run, url}: {run: Replay; url: string}) {
  const base = url + "/" + run.id + "/";
  return (
    <li className="space-y-1 border-t pt-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <strong className="font-medium">{modes[run.mode]}</strong>
        <span className="text-muted-foreground">{formatBeijingTime(run.created)} 北京时间</span>
        {run.status === "running" && <span>正在复算…</span>}
        {run.processed != null && <span>已处理 {run.processed} / {run.planned ?? "—"} 轮</span>}
        {run.reused != null && <span>复用 {run.reused} 项</span>}
        {!!run.errors && <span className="text-destructive">模型异常 {run.errors} 项</span>}
        {!!run.invalidMixes && <span className="text-destructive">混音校验失败 {run.invalidMixes} 轮，已排除对应问句音频</span>}
      </div>
      {run.status === "failed" && <p className="text-destructive">复算未完成。
        {run.invalidEvidence ? "请核对采集清单、已上传的逐轮证据和输出目录权限。" : "请检查服务器 Python 环境和模型配置。"}原报告已保留。</p>}
      {run.status === "completed" && <>
        <VoicePlatformHealth health={run.health} />
        <VoiceMetricProgress metricProgress={run.metricProgress} />
        <VoiceSegmentMos segment={run.segment} retries={run.retries} />
        <VoiceSupplementary supplementary={run.supplementary} />
        <VoiceRecordingSummary recording={run.recording} environment={run.environment} />
      </>}
      {run.status === "completed" && (
        <div className="flex flex-wrap gap-4 text-primary">
          <a className="hover:underline" href={base+"turns.html"} target="_blank" rel="noreferrer">查看复算报告</a>
          <a className="hover:underline" href={base+"turns.csv"}>下载逐轮 CSV</a>
          <a className="hover:underline" href={base+"summary.json"}>下载汇总 JSON</a>
        </div>
      )}
    </li>
  );
}

export function VoiceReplayPanel({url, initial, available}: {url:string; initial:Replay[]; available:boolean}) {
  const [runs, setRuns] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const running = runs.some(r => r.status === "running");
  useEffect(() => {
    if (!running) return;
    const controller = new AbortController();
    async function refresh() {
      try {
        const response = await fetch(url, {cache:"no-store", signal:controller.signal});
        if (!response.ok) throw new Error();
        setRuns(await response.json());
        setError("");
      } catch {
        if (!controller.signal.aborted) setError("进度暂时不可用，稍后自动重试。");
      }
      if (!controller.signal.aborted) timer = window.setTimeout(refresh, 5000);
    }
    let timer = window.setTimeout(refresh, 5000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [url, running]);

  async function start(mode: ReplayMode) {
    if (busy || running || !window.confirm(descriptions[mode]+"\n仅使用本批已上传的证据，单独生成报告。继续吗？")) return;
    setBusy(true);
    setError("");
    try {
      const res = await fetch(url, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({mode})});
      const body = await res.json();
      if (res.ok) setRuns(body);
      else {
        setError(body.error || "复算未启动");
        if (res.status === 409) {
          const current = await fetch(url, {cache:"no-store"});
          if (current.ok) setRuns(await current.json());
        }
      }
    } catch { setError("未收到服务器确认。请刷新检查复算记录，避免重复提交。"); }
    finally { setBusy(false); }
  }
  return (
    <section className="space-y-2 rounded-lg border p-3 text-sm">
      <h4 className="font-semibold">历史证据复算</h4>
      <p className="text-xs text-muted-foreground">{available
        ? "仅复算本次执行，不操作设备，不覆盖上方原始成绩。离线复算不调用模型，补算和重新评分可能计费。"
        : "缺少本批采集清单或原始证据，无法发起复算。"}</p>
      {available && <div className="flex flex-wrap gap-2">
        {(Object.keys(modes) as ReplayMode[]).map(mode => (
          <Button key={mode} size="sm" type="button" variant="outline" disabled={busy || running}
            onClick={() => start(mode)} title={descriptions[mode]}>{modes[mode]}</Button>
        ))}
      </div>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {runs.length > 0 && <ul aria-live="polite" className="space-y-2 text-xs">
        {runs.map(run => <Report key={run.id} url={url} run={run} />)}
      </ul>}
    </section>
  );
}
