"use client";

import { type FormEvent, useEffect, useState } from "react";
import * as Tabs from "@radix-ui/react-tabs";
import { CloudAgentSettingsForm } from "@/components/cloud-agent-settings-form";
import { DeviceSettingsForm } from "@/components/device-settings-form";
import { Button } from "@/components/ui/button";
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

  const inputClass = "w-full rounded-md border bg-background px-3 py-2 text-sm";
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">评测流程使用 vl_eval。其他模型配置也可在这里维护。</p>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {message && <p role="status" className="text-sm">{message}</p>}
      {!data && !error && <p className="text-sm text-muted-foreground">加载中…</p>}
      {data && (
        <form onSubmit={save} className="space-y-5 rounded-lg border bg-card p-5">
          <label className="block max-w-sm space-y-2 text-sm">
            <span>模型配置</span>
            <select className={inputClass} value={profile} disabled={saving} onChange={(event) => {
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
            {fields.map(({ key, label, kind }) => (
              <label key={key} className="block min-w-0 space-y-2 text-sm">
                <span>{label}</span>
                <Input
                  type={kind || "text"}
                  step={kind === "number" ? "any" : undefined}
                  value={values[key] ?? ""}
                  autoComplete={kind === "password" ? "new-password" : "off"}
                  placeholder={kind === "password" && data.models[profile]?.api_key ? "已配置，留空保留" : undefined}
                  onChange={(event) => setValues((old) => ({ ...old, [key]: event.target.value }))}
                />
              </label>
            ))}
          </div>
          <label className="block space-y-2 text-sm">
            <span>其他参数（JSON）</span>
            <textarea className={`${inputClass} min-h-28 font-mono`} value={extra} spellCheck={false}
              onChange={(event) => setExtra(event.target.value)} />
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <Button disabled={saving}>{saving ? "保存中…" : "保存配置"}</Button>
            <p className="break-all text-xs text-muted-foreground">{data.path}</p>
          </div>
        </form>
      )}
    </div>
  );
}

export function SystemSettings({ cloud }: { cloud: boolean }) {
  const tabClass = "rounded-md px-4 py-2 text-sm font-medium text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring data-[state=active]:bg-primary data-[state=active]:text-primary-foreground";
  return (
    <div className="animate-rise max-w-4xl space-y-5">
      <h1 className="font-display text-3xl font-semibold">系统配置</h1>
      <Tabs.Root defaultValue="device" className="space-y-4">
        <Tabs.List aria-label="系统配置分类" className="inline-flex flex-wrap gap-1 rounded-lg border bg-card p-1">
          <Tabs.Trigger value="device" className={tabClass}>设备与评测</Tabs.Trigger>
          <Tabs.Trigger value="models" className={tabClass}>模型配置</Tabs.Trigger>
          {cloud && <Tabs.Trigger value="agent" className={tabClass}>现场 Agent</Tabs.Trigger>}
        </Tabs.List>
        <Tabs.Content value="device" forceMount className="data-[state=inactive]:hidden">
          <DeviceSettingsForm />
        </Tabs.Content>
        <Tabs.Content value="models" forceMount className="data-[state=inactive]:hidden">
          <ModelSettingsForm />
        </Tabs.Content>
        {cloud && <Tabs.Content value="agent"><CloudAgentSettingsForm /></Tabs.Content>}
      </Tabs.Root>
    </div>
  );
}
