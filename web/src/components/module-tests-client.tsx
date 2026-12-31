"use client";

import { Fragment, useEffect, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import { ChevronRight } from "lucide-react";
import { CloudDeviceSelect, selectedCloudDevice, useCloudDevices } from "@/components/cloud-device-select";
import { caseLabel, evaluationLabel, ModuleCaseBadge, ModuleTestEvidence, ModuleTestProgress, type ModuleEvaluation } from "@/components/module-test-results";
import { ScreenshotPreview } from "@/components/screenshot-preview";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatBeijingTime } from "@/lib/beijing-time";
import { moduleResultFilters, type ModuleBatchScope, type ModuleResultFilter } from "@/lib/module-result-filter";
import type { ModuleElement, ModuleScan } from "@/lib/module-scan-store";

type Scan = Omit<ModuleScan, "connectionId" | "expiresAt"> & { elementCount: number; page?: number; totalPages?: number;
  resultFilter?: ModuleResultFilter; filteredElementCount?: number; evaluation?: ModuleEvaluation | null;
  evaluationStatus?: ModuleEvaluation["status"]; executionError?: string };
type RerunSelection = { caseId: string } | { scope: ModuleBatchScope };
const shortStatus: Record<Scan["status"], string> = {
  queued: "等待现场 Agent", scanning: "采集页面", recognizing: "识别元素", started: "评测已下发", error: "异常结束",
};
const active = (scan: Scan) => scan.status === "queued" || scan.status === "scanning" || scan.status === "recognizing" || scan.evaluation?.active === true;
const statusLabel = (scan: Scan) => {
  if (scan.executionError) return "评测异常";
  const status = scan.evaluation?.status ?? scan.evaluationStatus;
  return status ? evaluationLabel[status] : shortStatus[scan.status];
};
const formatLabel: Record<ModuleElement["format"], string> = { text: "普通文字", icon: "图标", art: "图片或艺术字", video: "视频卡片" };
const sectionClass = "space-y-4 rounded-xl border bg-card p-5";
const resultLabel = (result: ModuleResultFilter, evaluating?: boolean) =>
  result === "all" ? "全部" : result === "pending" && !evaluating ? "未执行" : caseLabel[result];

function ModuleHistory({ items, currentId, error, onSelect }: { items: Scan[]; currentId: string; error: string; onSelect: (id: string) => void }) {
  return <Card className="min-w-0 overflow-hidden">
    <CardHeader className="border-b px-4 py-3 sm:px-5"><CardTitle>历史任务</CardTitle></CardHeader>
    {error && <p role="alert" className="px-4 py-3 text-sm text-red-700">{error}</p>}
    {items.length ? <ul aria-label="近期模块测试任务" className="max-h-80 divide-y overflow-y-auto overscroll-y-contain lg:max-h-[28rem]">
      {items.map((item) => <li key={item.id}>
        <button type="button" onClick={() => onSelect(item.id)} aria-current={currentId === item.id ? "true" : undefined}
          className="flex w-full items-center justify-between gap-2 px-4 py-2.5 text-left hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring aria-[current=true]:bg-muted sm:px-5">
          <span className="min-w-0 space-y-0.5">
            <span className="block truncate text-sm font-medium" title={`${item.app} · ${item.tab}`}>{item.app} · {item.tab}</span>
            <time dateTime={item.createdAt} title="创建时间（北京时间）" className="block text-xs tabular-nums text-muted-foreground">
              {formatBeijingTime(item.createdAt)}
            </time>
            <span className="block text-xs text-muted-foreground">{statusLabel(item)}</span>
          </span>
          <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        </button>
      </li>)}
    </ul> : !error && <p className="px-4 py-3 text-sm text-muted-foreground">暂无模块测试任务。</p>}
  </Card>;
}

export function ModuleTestsClient() {
  const { devices, loadError } = useCloudDevices();
  const [agent, setAgent] = useState("");
  const [app, setApp] = useState("");
  const [tab, setTab] = useState("");
  const [packageName, setPackageName] = useState("");
  const [textMode, setTextMode] = useState(true);
  const [maxFrames, setMaxFrames] = useState(40);
  const [posting, setPosting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState("");
  const [stopError, setStopError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [scan, setScan] = useState<Scan | null>(null);
  const [items, setItems] = useState<Scan[]>([]);
  const [historyError, setHistoryError] = useState("");
  const initialId = useSearchParams().get("id") ?? "";
  const [currentId, setCurrentId] = useState(initialId);
  const [elementPage, setElementPage] = useState(1);
  const [resultFilter, setResultFilter] = useState<ModuleResultFilter>("all");
  const [selectedCase, setSelectedCase] = useState<string>();
  const [rerunning, setRerunning] = useState<RerunSelection>();
  const [rerunError, setRerunError] = useState<{ scanId: string; caseId?: string; detail: string }>();
  const [refreshVersion, setRefreshVersion] = useState(0);
  const available = devices?.filter((device) => device.online && device.deviceOk && device.moduleScanSupported && device.moduleRealtimeSupported) ?? [];
  const chosen = selectedCloudDevice(available, agent);
  const scanId = scan?.id;
  const scanStatus = scan?.status;
  const evaluationStatus = scan?.evaluation?.status;

  useEffect(() => {
    if (!currentId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const query = new URLSearchParams({ id: currentId, page: String(elementPage), result: resultFilter });
        const response = await fetch(`/api/module-tests?${query}`, { signal: controller.signal, cache: "no-store" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error ?? "无法获取模块测试状态");
        if (controller.signal.aborted) return;
        setStatusError("");
        setScan(data);
        if (active(data)) timer = setTimeout(refresh, 2500);
      } catch (problem) {
        if (controller.signal.aborted) return;
        setStatusError(problem instanceof Error ? problem.message : "无法获取模块测试状态");
        timer = setTimeout(refresh, 5000);
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [currentId, elementPage, refreshVersion, resultFilter]);

  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/module-tests", { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("无法读取历史任务");
        const data = await response.json();
        if (controller.signal.aborted) return;
        setItems(data.items);
        setHistoryError("");
      }).catch(() => { if (!controller.signal.aborted) setHistoryError("无法读取历史任务"); });
    return () => controller.abort();
  }, [scanId, scanStatus, evaluationStatus]);

  async function start(event: FormEvent) {
    event.preventDefault();
    if (!chosen) return;
    setPosting(true);
    setError("");
    try {
      const response = await fetch("/api/module-tests", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agentId: chosen.agentId, app, tab, packageName, textMode, maxFrames }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error ?? "无法启动模块测试");
      setElementPage(1);
      setResultFilter("all");
      setSelectedCase(undefined);
      setRerunError(undefined);
      setStopError("");
      setScan(data);
      setCurrentId(data.id);
      window.history.replaceState(null, "", `/module-tests?id=${encodeURIComponent(data.id)}`);
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "无法启动模块测试");
    } finally {
      setPosting(false);
    }
  }

  function show(id: string) {
    if (id === currentId) return;
    setScan(null);
    setError("");
    setStatusError("");
    setStopError("");
    setElementPage(1);
    setResultFilter("all");
    setSelectedCase(undefined);
    setRerunError(undefined);
    setCurrentId(id);
    window.history.replaceState(null, "", `/module-tests?id=${encodeURIComponent(id)}`);
  }

  async function stop() {
    if (!scan) return;
    setStopError("");
    setStopping(true);
    try {
      const response = await fetch("/api/module-tests", {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: scan.id, action: "stop" }),
      });
      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error ?? "无法停止模块评测");
      }
      setRefreshVersion((version) => version + 1);
    } catch (problem) {
      setStopError(problem instanceof Error ? problem.message : "无法停止模块评测");
    } finally {
      setStopping(false);
    }
  }

  async function rerun(selection: RerunSelection, confirmation?: string) {
    if (!scan || rerunning || scan.evaluation?.active) return;
    if (confirmation && !window.confirm(confirmation)) return;
    const scanId = scan.id;
    const caseId = "caseId" in selection ? selection.caseId : undefined;
    setRerunning(selection);
    setRerunError(undefined);
    try {
      const response = await fetch("/api/module-tests", {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: scanId, action: caseId ? "rerun-case" : "rerun-batch", ...selection,
          page: scan.page, result: resultFilter }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error ?? "无法重跑模块用例");
      setScan((current) => current?.id === scanId && current.resultFilter === resultFilter ? data : current);
      setRefreshVersion((version) => version + 1);
    } catch (problem) {
      setRerunError({ scanId, caseId, detail: problem instanceof Error ? problem.message : "无法重跑模块用例" });
    } finally {
      setRerunning(undefined);
    }
  }

  const rows = new Map(scan?.evaluation?.rows.map((row) => [row.id, row]));
  const evaluation = scan?.evaluation;
  const batchScope: ModuleBatchScope | undefined = resultFilter === "all" ? "non_success" : resultFilter === "running" ? undefined : resultFilter;
  const batchCount = evaluation && batchScope
    ? batchScope === "non_success"
      ? evaluation.done - evaluation.counts.passed + evaluation.counts.pending
      : evaluation.counts[batchScope]
    : 0;
  const batchLabel = batchScope === "non_success" ? "批量重跑未通过用例" : "批量重跑筛选结果";
  const refreshingResults = (scan?.resultFilter ?? "all") !== resultFilter;
  const page = scan?.page ?? 1;
  const frameLink = (index: number) => `/api/module-tests?id=${encodeURIComponent(scan?.id ?? "")}&frame=${index}`;
  const configuration = <form onSubmit={start} className={sectionClass} aria-label="模块评测配置">
      <h2 className="font-semibold">评测配置</h2>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-1">
        <CloudDeviceSelect id="module-device" label="测试设备" value={chosen?.agentId ?? ""} devices={available}
          disabled={posting} onChange={setAgent} help={loadError ? "无法读取设备列表" : available.length ? undefined : "需要在线且已更新的现场 Agent"} />
        <div className="space-y-2">
          <Label htmlFor="module-app">App 名称</Label>
          <Input id="module-app" placeholder="例如 芒果TV" value={app} onChange={(event) => setApp(event.target.value)} maxLength={80} required />
        </div>
        <div className="space-y-2">
          <Label htmlFor="module-tab">页签名称</Label>
          <Input id="module-tab" placeholder="例如 热播" value={tab} onChange={(event) => setTab(event.target.value)} maxLength={80} required />
        </div>
        <div className="space-y-2">
          <Label htmlFor="module-package">Android 包名（选填）</Label>
          <Input id="module-package" value={packageName} onChange={(event) => setPackageName(event.target.value)}
            placeholder="未配置 App 名称时填写，例如 com.mgtv.auto" maxLength={160} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="module-mode">评测输入</Label>
          <select id="module-mode" className="h-10 w-full rounded-md border bg-card px-3 text-sm"
            value={textMode ? "text" : "voice"} onChange={(event) => setTextMode(event.target.value === "text")}>
            <option value="text">ADB 文字接口</option><option value="voice">真实语音链路（TTS 外放）</option>
          </select>
          <p className="text-xs text-muted-foreground">每次点击前都播放唤醒词。查找用例时的滑动和返回由 ADB 执行。</p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="module-limit">截图上限</Label>
          <Input id="module-limit" type="number" min={1} max={40} value={maxFrames} onChange={(event) => setMaxFrames(Number(event.target.value))} required />
        </div>
      </div>
      <Button type="submit" disabled={!chosen || posting || Boolean(scan && active(scan) && scan.agentId === chosen?.agentId)}>
        {posting ? "正在下发…" : "采集并开始评测"}
      </Button>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    </form>;

  const results = <>
    {statusError && <p role="alert" className="text-sm text-red-700">{statusError}</p>}
    {!scan && !statusError && <section className={sectionClass}>
      <h2 className="font-semibold">评测结果</h2>
      <p className="text-sm text-muted-foreground">{currentId ? "正在读取任务进度和结果…" : "开始采集后可在这里查看进度。选择左侧任务可查看历史结果。"}</p>
    </section>}
    {scan && <section className={sectionClass}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold">{scan.app} · {scan.tab}</h2>
          <p role="status" className="mt-1 text-sm text-muted-foreground">{statusLabel(scan)} · 已截图 {scan.frameCount} 屏 · 已识别 {scan.recognized} 屏</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {scan.datasetId && <a className={buttonVariants({variant: "outline"})} href={`/api/datasets/${scan.datasetId}`}>下载评测集</a>}
          {scan.evaluation?.active && <Button type="button" variant="outline" disabled={stopping || scan.evaluation.stopping} onClick={stop}>
            {stopping || scan.evaluation.stopping ? "正在停止…" : "停止评测"}
          </Button>}
          {scan.jobId && scan.evaluation && !scan.evaluation.active && <a className={buttonVariants({ variant: "outline" })} href={`/api/runs/${scan.jobId}/export`}>导出结果</a>}
        </div>
      </div>
      {scan.complete === false && <p className="text-sm text-amber-700">采集已达上限或部分列表未确认到底，评测只覆盖已采集区域。</p>}
      {stopError && <p role="alert" className="text-sm text-red-700">{stopError}</p>}
      {(scan.error || scan.executionError) && <p role="alert" className="text-sm text-red-700">{scan.error || scan.executionError}</p>}
      {scan.evaluation && <ModuleTestProgress key={`${scan.id}:${scan.evaluation.attempt}`} id={scan.id} evaluation={scan.evaluation} textMode={scan.textMode} />}
      {scan.frameCount > 0 && <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
        {Array.from({length: scan.frameCount}, (_, index) => <ScreenshotPreview key={index} src={frameLink(index)} label={`第 ${index + 1} 屏`} compact />)}
      </div>}
      {scan.elementCount > 0 && <>
        <h3 className="text-sm font-semibold">可点击元素 {scan.elementCount} 个{scan.executable !== undefined ? `，自动评测 ${scan.executable} 个` : ""}</h3>
        {evaluation && <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="space-y-2">
            <h4 className="text-xs font-medium text-muted-foreground">评测结果筛选</h4>
            <div role="group" aria-label="评测结果筛选" className="flex flex-wrap gap-1.5">
              {moduleResultFilters.filter((filter) => filter !== "running" || evaluation.active || resultFilter === "running").map((filter) =>
                <Button key={filter} type="button" size="sm" variant={resultFilter === filter ? "default" : "outline"}
                  aria-pressed={resultFilter === filter} onClick={() => {
                    setResultFilter(filter);
                    setElementPage(1);
                    setSelectedCase(undefined);
                    setRerunError(undefined);
                  }}>
                  {resultLabel(filter, evaluation.active)}
                </Button>)}
            </div>
          </div>
          {!evaluation.active && batchScope && <Button type="button" size="sm" variant="outline"
            disabled={Boolean(rerunning) || refreshingResults || !batchCount}
            onClick={() => void rerun({ scope: batchScope },
              `${batchLabel}？本次会重新执行 ${batchCount} 条用例，覆盖这些用例的原结果。`)}>
            {rerunning && "scope" in rerunning ? "正在提交…" : `${batchLabel}（${batchCount}）`}
          </Button>}
        </div>}
        {rerunError?.scanId === scan.id && !rerunError.caseId &&
          <p role="alert" className="text-sm text-red-700">{rerunError.detail}</p>}
        {!refreshingResults && resultFilter !== "all" && <p className="text-xs text-muted-foreground" aria-live="polite">
          符合筛选条件的用例 {scan.filteredElementCount ?? 0} 条
        </p>}
        {refreshingResults ? <p role="status" className="text-sm text-muted-foreground">正在筛选评测结果…</p>
          : !scan.elements?.length ? <p role="status" className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">没有符合筛选条件的用例。</p>
          : <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b text-muted-foreground"><tr><th className="p-2">元素</th><th className="p-2">类型</th><th className="p-2">图中文字</th><th className="p-2">文本语料 / 预期结果</th><th className="p-2">评测结果</th><th className="p-2">截图</th></tr></thead>
            <tbody>{scan.elements?.map((element, index) => {
              const row = element.caseId ? rows.get(element.caseId) : undefined;
              const expanded = Boolean(row && selectedCase === row.id);
              const canRerun = Boolean(scan.evaluation && !scan.evaluation.active && !element.risk);
              return <Fragment key={element.caseId ?? `${element.frame}-${index}`}>
                <tr className="border-b align-top">
                  <td className="p-2 font-medium">{element.name}{element.section && <span className="block text-xs text-muted-foreground">{element.section}</span>}</td>
                  <td className="p-2 whitespace-nowrap">{formatLabel[element.format]}</td>
                  <td className="max-w-60 p-2">{element.imageText.join("、") || "—"}</td>
                  <td className="max-w-72 p-2">{element.utterance ?? (element.risk ? "仅列出，待人工确认" : "待生成")}
                    {element.expected && <p className="mt-1 text-xs text-muted-foreground">{element.expected}</p>}
                  </td>
                  <td className="max-w-60 p-2">
                    {row ? <ModuleCaseBadge status={row.status} active={Boolean(evaluation?.active)} /> : "—"}
                    {(row?.error || (row?.status === "running" && row.phase)) && <p className="mt-1 break-words text-xs text-muted-foreground">{row.error || row.phase}</p>}
                    {row && <div className="mt-1 flex flex-wrap gap-2">
                      {(row.evidence || row.error || expanded) && <button type="button" className="text-primary underline-offset-4 hover:underline"
                        aria-expanded={expanded} onClick={() => setSelectedCase(expanded ? undefined : row.id)}>
                        {expanded ? "收起详情" : "查看详情"}
                      </button>}
                      {canRerun && <button type="button" className="text-primary underline-offset-4 hover:underline disabled:opacity-50"
                        disabled={Boolean(rerunning)} onClick={() => void rerun({ caseId: row.id })}>
                        {rerunning && "caseId" in rerunning && rerunning.caseId === row.id ? "正在提交…" : "重跑用例"}
                      </button>}
                    </div>}
                    {row && rerunError?.scanId === scan.id && rerunError.caseId === row.id && <p role="alert" className="mt-1 text-xs text-red-700">{rerunError.detail}</p>}
                  </td>
                  <td className="whitespace-nowrap p-2"><ScreenshotPreview src={frameLink(element.frame)} label={`第 ${element.frame + 1} 屏`} compact /></td>
                </tr>
                {expanded && row && <tr className="border-b"><td colSpan={6} className="px-2 py-3">
                  {row.evidence ? <ModuleTestEvidence key={`${scan.id}:${row.id}:${scan.evaluation?.attempt}:${row.status}`}
                    id={scan.id} caseId={row.id} name={element.name} /> :
                    <div className="space-y-2 rounded-lg border bg-muted/30 p-4">
                      <h3 className="font-semibold">{row.id} · {element.name}</h3>
                      <p className="break-words text-muted-foreground">{row.error || row.phase || "暂无评测证据"}</p>
                    </div>}
                </td></tr>}
              </Fragment>;
            })}</tbody>
          </table>
        </div>}
        {!refreshingResults && (scan.totalPages ?? 1) > 1 && <div className="flex items-center justify-end gap-2 text-sm">
          <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setElementPage(page - 1)}>上一页</Button>
          <span>{page} / {scan.totalPages}</span>
          <Button variant="outline" size="sm" disabled={page >= (scan.totalPages ?? 1)} onClick={() => setElementPage(page + 1)}>下一页</Button>
        </div>}
      </>}
    </section>}
  </>;

  return <main className="mx-auto w-full max-w-[100rem] space-y-6 p-4 md:p-7">
    <header>
      <h1 className="text-2xl font-semibold">模块测试</h1>
      <p className="mt-2 text-sm text-muted-foreground">采集指定页签并自动执行用例。模型在后台评判点击后逐秒抽取的录屏画面，设备继续执行下一条。</p>
    </header>
    <div className="grid items-start gap-4 lg:grid-cols-[minmax(17rem,20rem)_minmax(0,1fr)] lg:gap-5">
      <aside className="min-w-0 space-y-4">
        {configuration}
        <ModuleHistory items={items} currentId={currentId} error={historyError} onSelect={show} />
      </aside>
      <div className="min-w-0 space-y-4">{results}</div>
    </div>
  </main>;
}
