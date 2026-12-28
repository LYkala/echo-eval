"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import { CloudDeviceSelect, selectedCloudDevice, useCloudDevices } from "@/components/cloud-device-select";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { ModuleElement, ModuleScan } from "@/lib/module-scan-store";

type Scan = Omit<ModuleScan, "connectionId" | "expiresAt"> & { elementCount: number };
const shortStatus: Record<Scan["status"], string> = {
  queued: "等待现场 Agent", scanning: "采集页面", recognizing: "识别元素", started: "已下发实时评测", error: "异常结束",
};
const active = (status: Scan["status"]) => status === "queued" || status === "scanning" || status === "recognizing";
const formatLabel: Record<ModuleElement["format"], string> = { text: "普通文字", icon: "图标", art: "图片或艺术字", video: "视频卡片" };
const sectionClass = "space-y-4 rounded-xl border bg-card p-5";

export function ModuleTestsClient() {
  const { devices, loadError } = useCloudDevices();
  const [agent, setAgent] = useState("");
  const [app, setApp] = useState("");
  const [tab, setTab] = useState("");
  const [packageName, setPackageName] = useState("");
  const [textMode, setTextMode] = useState(true);
  const [maxFrames, setMaxFrames] = useState(40);
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState("");
  const [scan, setScan] = useState<Scan | null>(null);
  const [items, setItems] = useState<Scan[]>([]);
  const initialId = useSearchParams().get("id") ?? "";
  const [currentId, setCurrentId] = useState(initialId);
  const [elementPage, setElementPage] = useState(0);
  const available = devices?.filter((device) => device.online && device.deviceOk && device.moduleScanSupported && device.moduleRealtimeSupported) ?? [];
  const chosen = selectedCloudDevice(available, agent);
  const scanStatus = scan?.status;

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const query = currentId ? `?id=${encodeURIComponent(currentId)}` : "";
        const response = await fetch(`/api/module-tests${query}`, { signal: controller.signal, cache: "no-store" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error ?? "无法获取模块测试状态");
        if (controller.signal.aborted) return;
        if (currentId) {
          setScan(data);
          if (active(data.status)) timer = setTimeout(refresh, 2500);
        } else {
          setItems(data.items);
        }
      } catch (problem) {
        if (controller.signal.aborted) return;
        setError(problem instanceof Error ? problem.message : "无法获取模块测试状态");
        if (currentId) timer = setTimeout(refresh, 5000);
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [currentId]);

  useEffect(() => {
    if (!scanStatus || active(scanStatus)) return;
    const controller = new AbortController();
    void fetch("/api/module-tests", { cache: "no-store", signal: controller.signal })
      .then((response) => response.ok ? response.json() : null)
      .then((data) => { if (data && !controller.signal.aborted) setItems(data.items); }).catch(() => {});
    return () => controller.abort();
  }, [scanStatus]);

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
      setElementPage(0);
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
    setScan(null);
    setError("");
    setElementPage(0);
    setCurrentId(id);
    window.history.replaceState(null, "", `/module-tests?id=${encodeURIComponent(id)}`);
  }

  const currentElements = scan?.elements?.slice(elementPage * 20, elementPage * 20 + 20) ?? [];
  const frameLink = (index: number) => `/api/module-tests?id=${encodeURIComponent(scan?.id ?? "")}&frame=${index}`;
  return <main className="mx-auto w-full max-w-[76rem] space-y-6 p-4 md:p-7">
    <header>
      <h1 className="text-2xl font-semibold">模块测试</h1>
      <p className="mt-2 text-sm text-muted-foreground">指定应用和页签。采集完成后，模型生成评测集并逐条实时评测，视频用例采集点击后 6 秒的画面。</p>
    </header>
    <form onSubmit={start} className={sectionClass}>
      <div className="grid gap-4 md:grid-cols-2">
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
        </div>
        <div className="space-y-2">
          <Label htmlFor="module-limit">截图上限</Label>
          <Input id="module-limit" type="number" min={1} max={40} value={maxFrames} onChange={(event) => setMaxFrames(Number(event.target.value))} required />
        </div>
      </div>
      <Button type="submit" disabled={!chosen || posting || Boolean(scan && active(scan.status) && scan.agentId === chosen?.agentId)}>
        {posting ? "正在下发…" : "采集并开始评测"}
      </Button>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    </form>
    {scan && <section className={sectionClass}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold">{scan.app} · {scan.tab}</h2>
          <p role="status" className="mt-1 text-sm text-muted-foreground">{shortStatus[scan.status]} · 已截图 {scan.frameCount} 屏 · 已识别 {scan.recognized} 屏</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {scan.datasetId && <a className={buttonVariants({variant: "outline"})} href={`/api/datasets/${scan.datasetId}`}>下载评测集</a>}
          {scan.jobId && <Link className={buttonVariants()} href={`/runs/${scan.jobId}`}>查看评测任务</Link>}
        </div>
      </div>
      {scan.complete === false && <p className="text-sm text-amber-700">采集已达上限或部分列表未确认到底，评测只覆盖已采集区域。</p>}
      {scan.error && <p role="alert" className="text-sm text-red-700">{scan.error}</p>}
      {scan.frameCount > 0 && <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
        {Array.from({length: scan.frameCount}, (_, index) => <a key={index} href={frameLink(index)} target="_blank" rel="noreferrer" className="text-primary underline-offset-4 hover:underline">第 {index + 1} 屏</a>)}
      </div>}
      {scan.elementCount > 0 && <>
        <h3 className="text-sm font-semibold">可点击元素 {scan.elementCount} 个{scan.executable !== undefined ? `，自动评测 ${scan.executable} 个` : ""}</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b text-muted-foreground"><tr><th className="p-2">元素</th><th className="p-2">类型</th><th className="p-2">图中文字</th><th className="p-2">文本语料 / 结果</th><th className="p-2">截图</th></tr></thead>
            <tbody>{currentElements.map((element, index) => <tr key={`${element.frame}-${index}`} className="border-b align-top">
              <td className="p-2 font-medium">{element.name}{element.section && <span className="block text-xs text-muted-foreground">{element.section}</span>}</td>
              <td className="p-2 whitespace-nowrap">{formatLabel[element.format]}</td>
              <td className="max-w-60 p-2">{element.imageText.join("、") || "—"}</td>
              <td className="max-w-72 p-2">{element.utterance ?? (element.risk ? "仅列出，待人工确认" : "待生成")}
                {element.expected && <p className="mt-1 text-xs text-muted-foreground">{element.expected}</p>}
              </td>
              <td className="p-2 whitespace-nowrap"><a href={frameLink(element.frame)} target="_blank" rel="noreferrer" className="text-primary">第 {element.frame + 1} 屏</a></td>
            </tr>)}</tbody>
          </table>
        </div>
        {scan.elementCount > 20 && <div className="flex items-center justify-end gap-2 text-sm">
          <Button variant="outline" size="sm" disabled={elementPage === 0} onClick={() => setElementPage(elementPage - 1)}>上一页</Button>
          <span>{elementPage + 1} / {Math.ceil(scan.elementCount / 20)}</span>
          <Button variant="outline" size="sm" disabled={(elementPage + 1) * 20 >= scan.elementCount} onClick={() => setElementPage(elementPage + 1)}>下一页</Button>
        </div>}
      </>}
    </section>}
    {items.length > 0 && <section className={sectionClass}>
      <h2 className="font-semibold">最近的模块测试</h2>
      <ul className="divide-y">{items.map((item) => <li key={item.id}>
        <button type="button" onClick={() => show(item.id)} aria-current={currentId === item.id ? "true" : undefined}
          className="flex w-full flex-wrap justify-between gap-2 px-1 py-3 text-left text-sm hover:text-primary">
          <span>{item.app} · {item.tab}</span><span className="text-muted-foreground">{shortStatus[item.status]} · {new Date(item.createdAt).toLocaleString("zh-CN")}</span>
        </button>
      </li>)}</ul>
    </section>}
  </main>;
}
