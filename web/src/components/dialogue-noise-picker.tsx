"use client";

import { useEffect, useRef, useState } from "react";
import { Headphones } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { languages, noiseKinds, validNoisePlan, type NoisePlan } from "@/lib/dialogue-noise";

const selectClass = "mt-1 block w-full rounded-md border bg-background p-2 text-sm";

function Preview({plan, datasetId, caseId}: {plan: NoisePlan; datasetId: string; caseId: string}) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  async function listen() {
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/api/datasets/noise-preview", {
        method: "POST", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({plan, datasetId, caseId}), signal: controller.signal,
      });
      if (!response.ok) throw Error((await response.json()).error);
      const blob = await response.blob();
      if (!controller.signal.aborted) setUrl(URL.createObjectURL(blob));
    } catch (e) { setError(e instanceof Error ? e.message : "暂时无法试听"); }
    finally { setLoading(false); }
  }
  return <div className="space-y-2">
    {url ? <audio aria-label="首轮混噪问句" className="h-10 w-full" controls src={url} /> :
      <Button type="button" size="sm" variant="outline" disabled={loading || !datasetId || !validNoisePlan(plan)} onClick={listen}>
        <Headphones className="mr-1 h-4 w-4" />{loading ? "正在合成…" : "试听首轮混噪问句"}
      </Button>}
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
  </div>;
}

export function DialogueNoisePicker({plan, change, supported, datasetId, caseId, busy}: {
  plan?: NoisePlan; change: (p?: NoisePlan) => void; supported?: boolean; datasetId: string; caseId: string; busy: boolean;
}) {
  return <fieldset disabled={busy} className="space-y-3 rounded-lg border bg-muted/30 p-3 text-sm">
    <label className="block font-medium">问句混噪
      <select className={selectClass} value={plan?.kind || ""} onChange={e => {
        const kind = e.target.value as NoisePlan["kind"];
        const human = kind === "same" || kind === "opposite";
        change(kind ? {kind, language: human ? plan?.language || "zh" : "", snrDb: plan?.snrDb ?? 10,
          numbers: human ? plan?.numbers || [] : []} : undefined);
      }}>
        <option value="">关闭 · 原始问句</option>
        {Object.entries(noiseKinds).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
      </select>
    </label>
    {plan && <>
      {plan.language && <>
        <label className="block">干扰人声语种
          <select className={selectClass} value={plan.language}
            onChange={e => change({...plan, language:e.target.value as NoisePlan["language"]})}>
            {Object.entries(languages).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <span>干扰录音编号</span>
            <button type="button" className="text-xs text-primary" onClick={() => change({...plan,numbers:[]})}>
              {plan.numbers.length ? "恢复自动轮询" : "自动轮询"}
            </button>
          </div>
          <div className="grid grid-cols-5 gap-1.5">
            {Array.from({length:10}, (_,i) => i+1).map(n => {
              const on = plan.numbers.includes(n);
              return <button key={n} type="button" aria-pressed={on}
                className="rounded-md border bg-background py-1.5 text-xs tabular-nums aria-pressed:border-primary aria-pressed:bg-primary aria-pressed:text-primary-foreground"
                onClick={() => change({...plan, numbers:on ? plan.numbers.filter(v=>v!==n) : [...plan.numbers,n].sort((a,b)=>a-b)})}>
                {String(n).padStart(2,"0")}
              </button>;
            })}
          </div>
          <p className="text-xs text-muted-foreground">可多选。按原表顺序分配，男声、女声分别轮询，重跑沿用相同录音。</p>
        </div>
      </>}
      <div className="space-y-1.5">
        <label htmlFor="noise-snr">信噪比（dB）</label>
        <div className="flex flex-wrap items-center gap-2">
          {[0,5,10].map(n => <Button type="button" key={n} size="sm" variant={plan.snrDb===n ? "default" : "outline"}
            aria-pressed={plan.snrDb===n} onClick={()=>change({...plan,snrDb:n})}>{n} dB</Button>)}
          <Input id="noise-snr" type="number" min={-20} max={40} step="any" className="w-24" placeholder="自定义"
            value={Number.isFinite(plan.snrDb) ? plan.snrDb : ""} onChange={e=>change({...plan,snrDb:e.target.valueAsNumber})} />
        </div>
        <p className="text-xs text-muted-foreground">数值越小，干扰越强。仅问句播放时加入噪声，唤醒词和回答期间保持原样。</p>
      </div>
      {!validNoisePlan(plan) && <p className="text-xs text-destructive" role="alert">请填写 -20 至 40 dB。</p>}
      <Preview key={JSON.stringify([plan,datasetId,caseId])} plan={plan} datasetId={datasetId} caseId={caseId} />
      {supported === false && <p className="text-xs text-destructive" role="alert">当前设备需要更新 Agent 才能执行混噪任务。</p>}
    </>}
  </fieldset>;
}
