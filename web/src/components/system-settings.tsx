"use client";

import Link from "next/link";

import { type FormEvent, useEffect, useState } from "react";
import * as Tabs from "@radix-ui/react-tabs";
import { Braces, BrainCircuit, Cable, FileCog, Save, Settings2, SlidersHorizontal, TabletSmartphone } from "lucide-react";
import { DeviceSettingsForm } from "@/components/device-settings-form";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

type ModelSettings = { path: string; models: Record<string, Record<string, unknown>> };

const fields = [
  { key: "api_format", label: "API 格式" },
  { key: "model_id", label: "模型 ID" },
  { key: "base_url", label: "API 地址" },
  { key: "api_key", label: "API 密钥", kind: "password" },
  { key: "temperature", label: "温度", kind: "number" },
  { key: "timeout", label: "请求超时（秒）", kind: "number" },
  { key: "max_retries", label: "最大重试次数", kind: "number" },
  { key: "max_tokens", label: "最大输出 Token", kind: "number" },
];

function ModelSettingsForm() {
  const [data, setData] = useState<ModelSettings | null>(null);
  const [profile, setProfile] = useState("vl_eval");
  const [values, setValues] = useState<Record<string, string>>({});
  const [extra, setExtra] = useState("{}");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  function select(settings: ModelSettings, name: string) {
    const entry = settings.models[name] || {};
    setProfile(name);
    setValues(Object.fromEntries(fields.map(({ key }) => [key, key === "api_key" ? "" : String(entry[key] ?? "")])));
    setExtra(JSON.stringify(Object.fromEntries(
      Object.entries(entry).filter(([key]) => !fields.some((field) => field.key === key))
    ), null, 2));
  }

  useEffect(() => {
    async function load() {
      try {
        const response = await fetch("/api/config/models", { cache: "no-store" });
        const settings = await response.json();
        if (!response.ok) throw new Error(settings.error || "读取模型配置失败");
        setData(settings);
        select(settings, settings.models.vl_eval ? "vl_eval" : Object.keys(settings.models)[0] || "vl_eval");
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
    setMessage("");
    setError("");
    try {
      const advanced = JSON.parse(extra) as Record<string, unknown>;
      if (!advanced || typeof advanced !== "object" || Array.isArray(advanced)) {
        throw new Error("其他参数须为 JSON 对象");
      }
      const payload = { ...advanced };
      for (const { key, kind } of fields) {
        const value = (values[key] || "").trim();
        delete payload[key];
        if (value) payload[key] = kind === "number" ? Number(value) : value;
        else if (key === "api_key" && data.models[profile]?.api_key) payload[key] = "********";
      }
      const response = await fetch("/api/config/models", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile, values: payload }),
      });
      const settings = await response.json();
      if (!response.ok) throw new Error(settings.error || "保存失败");
      setData(settings);
      select(settings, profile);
      setMessage("已保存。后续模型请求将读取新配置。");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  const controlClass = "w-full rounded-md border border-input bg-card px-3 py-2 text-sm text-foreground focus-visible:border-primary/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/20";
  const renderField = ({ key, label, kind }: (typeof fields)[number]) => (
    <label key={key} className={`block min-w-0 space-y-1.5 text-sm ${key === "base_url" ? "sm:col-span-2" : ""}`}>
      <span className="font-medium">{label}</span>
      <Input
        type={kind || "text"}
        step={kind === "number" ? "any" : undefined}
        value={values[key] ?? ""}
        disabled={saving}
        autoComplete={kind === "password" ? "new-password" : "off"}
        placeholder={kind === "password" && data?.models[profile]?.api_key ? "已配置，留空保留" : undefined}
        onChange={(event) => setValues((old) => ({ ...old, [key]: event.target.value }))}
      />
    </label>
  );

  return (
    <div className="space-y-5">
      {error && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</p>}
      {message && <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{message}</p>}
      {!data && !error && <Card><p role="status" className="p-5 text-sm text-muted-foreground">加载模型配置…</p></Card>}
      {data && (
        <form onSubmit={save} className="space-y-5">
          <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
            <Card>
              <div className="border-b px-5 py-4">
                <h2 className="flex items-center gap-2 text-base font-semibold"><Cable aria-hidden="true" className="size-4 text-primary" />模型与接口</h2>
                <p className="mt-1 text-sm text-muted-foreground">评测流程使用 <code className="rounded bg-secondary px-1.5 py-0.5 text-xs text-foreground">vl_eval</code>。</p>
              </div>
              <CardContent className="space-y-4 pt-5">
                <label className="block max-w-sm space-y-1.5 text-sm">
                  <span className="font-medium">模型配置</span>
                  <select className={`${controlClass} h-10`} value={profile} disabled={saving} onChange={(event) => {
                    setMessage("");
                    setError("");
                    select(data, event.target.value);
                  }}>
                    {[...new Set(["vl_eval", ...Object.keys(data.models)])].map((name) => (
                      <option key={name} value={name}>{name}</option>
                    ))}
                  </select>
                </label>
                <div className="grid gap-4 sm:grid-cols-2">
                  {fields.filter(({ kind }) => kind !== "number").map(renderField)}
                </div>
              </CardContent>
            </Card>
            <Card>
              <div className="border-b px-5 py-4">
                <h2 className="flex items-center gap-2 text-base font-semibold"><SlidersHorizontal aria-hidden="true" className="size-4 text-primary" />请求参数</h2>
              </div>
              <CardContent className="space-y-5 pt-5">
                <div className="grid gap-4 sm:grid-cols-2">
                  {fields.filter(({ kind }) => kind === "number").map(renderField)}
                </div>
                <label className="block space-y-1.5 border-t pt-4 text-sm">
                  <span className="flex items-center gap-2 font-medium"><Braces aria-hidden="true" className="size-4 text-muted-foreground" />其他参数（JSON）</span>
                  <textarea className={`${controlClass} min-h-28 resize-y font-mono`} value={extra} disabled={saving} spellCheck={false}
                    onChange={(event) => setExtra(event.target.value)} />
                </label>
              </CardContent>
            </Card>
          </div>
          <Card className="flex flex-wrap items-center justify-between gap-4 px-5 py-4">
            <div className="min-w-0 space-y-1">
              <p className="flex items-center gap-2 text-sm font-medium"><FileCog aria-hidden="true" className="size-4 text-muted-foreground" />配置文件</p>
              <p className="break-all font-mono text-xs text-muted-foreground">{data.path}</p>
            </div>
            <Button type="submit" disabled={saving}>
              <Save aria-hidden="true" className="size-4" />{saving ? "保存中…" : "保存配置"}
            </Button>
          </Card>
        </form>
      )}
    </div>
  );
}

export function SystemSettings({ cloud }: { cloud: boolean }) {
  const tabClass = "flex flex-1 items-center justify-center gap-2 whitespace-nowrap rounded-lg px-3.5 py-2.5 text-sm font-semibold text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring data-[state=active]:bg-card data-[state=active]:text-primary data-[state=active]:shadow-sm sm:flex-initial";
  return (
    <div className="mx-auto max-w-[80rem] animate-rise space-y-6">
      <PageHeading
        icon={Settings2}
        title="系统配置"
        description={cloud ? "管理云端评测默认值与模型服务。现场 S50 的连接地址在笔记本 Agent 中设置。" : "管理 S50 设备连接、采集与评测默认值，以及模型服务。"}
        actions={cloud ? <Button asChild variant="outline"><Link href="/agents">设备管理</Link></Button> : undefined}
      />
      <Tabs.Root defaultValue="device" className="space-y-5">
        <Tabs.List aria-label="系统配置分类" className="flex gap-1 rounded-xl border bg-secondary/70 p-1.5 sm:inline-flex">
          <Tabs.Trigger value="device" className={tabClass}><TabletSmartphone aria-hidden="true" className="size-4" />{cloud ? "评测配置" : "设备与评测"}</Tabs.Trigger>
          <Tabs.Trigger value="models" className={tabClass}><BrainCircuit aria-hidden="true" className="size-4" />模型配置</Tabs.Trigger>
        </Tabs.List>
        <Tabs.Content value="device" forceMount className="data-[state=inactive]:hidden">
          <DeviceSettingsForm cloud={cloud} />
        </Tabs.Content>
        <Tabs.Content value="models" forceMount className="data-[state=inactive]:hidden">
          <ModelSettingsForm />
        </Tabs.Content>
      </Tabs.Root>
    </div>
  );
}
