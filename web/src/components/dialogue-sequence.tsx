"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DialogueStep, dialogueCatalog } from "@/lib/dialogue-sequence";
import type { JobMeta } from "@/lib/jobs";

const languages = ["zh", "en", "ar"] as const;
export const languageNames = {zh: "中文", en: "英语", ar: "埃及阿语"};
type Catalog = Awaited<ReturnType<typeof dialogueCatalog>>;
type Release = {id: string; site: string; app: {label: string}; reason: string};
const selectStyle = "h-10 min-w-0 w-full rounded-md border border-input bg-card px-2 text-sm";

export function DialogueSequencePicker({ steps, onChange, releases, disabled }: {
  steps: DialogueStep[];
  onChange: (steps: DialogueStep[]) => void;
  releases: Release[];
  disabled: boolean;
}) {
  const [catalog, setCatalog] = useState<Catalog>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/datasets/dialogue", { cache: "no-store", signal: controller.signal })
      .then(async res => {
        if (!res.ok) throw Error();
        const { items } = await res.json();
        if (!controller.signal.aborted) setCatalog(items);
      })
      .catch(() => { if (!controller.signal.aborted) setError("读取语种失败，请刷新后重试"); });
    return () => controller.abort();
  }, []);
  if (!catalog) return <p role="status" className="text-sm">{error || "正在读取用例集语种…"}</p>;
  const samples = languages.map(lang => catalog.find(d => d.language === lang && d.count === 10 && d.roundCount === 15));
  const ordered = (updated: DialogueStep[]) => onChange(updated.sort((a, b) => languages.indexOf(a.language) - languages.indexOf(b.language)));
  const update = (step: DialogueStep) => {
    const other = steps.filter(s => s.language !== step.language);
    ordered(step.datasetId ? [...other, step] : other);
  };
  return (
    <fieldset className="min-w-0 space-y-3 rounded-lg border bg-muted/25 p-3" disabled={disabled}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold">按语言选择主对话用例集</p>
        <div className="flex flex-wrap gap-2">
          {samples.every(d => !!d) && <Button type="button" size="sm" variant="outline"
            onClick={() => onChange(samples.map(d => ({language: d!.language, datasetId: d!.id, caseId: "", environment: "builtin"})))}>
            三语小样本 · 各 15 轮
          </Button>}
          {steps.some(s => s.caseId) && <Button type="button" size="sm" variant="outline"
            onClick={() => onChange(steps.map(s => ({...s, caseId: ""})))}>
            恢复全部用例
          </Button>}
          {steps.length > 0 && <Button type="button" size="sm" variant="outline"
            onClick={() => onChange(steps.map(s => ({...s, caseId: catalog.find(d => d.id === s.datasetId)?.firstCase || ""})))}>
            每集只跑首例
          </Button>}
        </div>
      </div>
      {languages.map(language => {
        const options = catalog.filter(d => d.language === language);
        const step = steps.find(s => s.language === language);
        const name = languageNames[language];
        const site = language === "zh" ? "CN-B" : "EG";
        const versions = releases.filter(r => !r.reason && r.site === site);
        return <div key={language} className="grid min-w-0 gap-2 sm:grid-cols-[5rem_minmax(0,1fr)_10rem] sm:items-center">
          <label className="text-sm font-medium" htmlFor={"sequence-" + language}>{name}</label>
          <select id={"sequence-" + language} className={selectStyle} value={step?.datasetId || ""}
            onChange={e => update({ language, datasetId: e.target.value, environment: "builtin", caseId: "" })}>
            <option value="">{options.length ? "不测试" : "暂无可用单语集"}</option>
            {options.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
          {step && <Input aria-label={name + "用例编号"} value={step.caseId} placeholder="用例编号，空为全部"
            onChange={e => update({...step, caseId: e.target.value})} />}
          {step && versions.length > 0 && <select className={selectStyle + " sm:col-start-2 sm:col-span-2"}
            aria-label={name + "助手版本"} value={step.environment} onChange={e => update({...step, environment: e.target.value})}>
            <option value="builtin">{site} · 内置版本</option>
            {versions.map(v => <option value={v.id} key={v.id}>{site} · {v.app.label} · {v.id.slice(0,10)}</option>)}
          </select>}
        </div>;
      })}
      <div aria-live="polite" className="space-y-1 border-t pt-3 text-sm">
        <p className="font-semibold text-primary">{steps.length ? steps.map(s => languageNames[s.language]).join(" → ") : "任选一种、两种或三种语言"}</p>
        <p className="text-xs leading-5 text-muted-foreground">
          {steps.length === 1 ? "当前按单个任务执行。" : "按上方顺序自动接续，每个语种单独评分。"}
          用例编号可用逗号分隔，留空跑整集。未选择的语种会跳过。
          {steps.length > 1 && "关闭网页后继续执行。停止或异常中断会取消后续语种。"}
        </p>
      </div>
    </fieldset>
  );
}

export function SequenceLinks({ sequence }: { sequence: NonNullable<JobMeta["sequence"]> }) {
  return <nav aria-label="连续测试任务" className="flex flex-wrap items-center gap-2 text-sm">
    <span>连续测试 {sequence.index + 1}/{sequence.steps.length}</span>
    {sequence.steps.map((step, i) => <Link key={step.id} href={"/runs/" + step.id} prefetch={false}
      aria-current={i === sequence.index ? "page" : undefined}
      className="rounded-md border px-2 py-1 hover:border-primary aria-[current=page]:bg-accent">
      {i + 1}. {languageNames[step.language]} · {step.count} 例
    </Link>)}
  </nav>;
}
