"use client";

import { type FormEvent, useEffect, useState } from "react";
import type { CloudAgentSettings } from "@/lib/cloud-agent-config";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export function CloudAgentSettingsForm() {
  const [settings, setSettings] = useState<CloudAgentSettings | null>(null);
  const [agentId, setAgentId] = useState("");
  const [newToken, setNewToken] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch("/api/config/agent", { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error("读取现场 Agent 配置失败");
        const data: CloudAgentSettings = await response.json();
        setSettings(data);
        setAgentId(data.agentId);
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
      }
    }
    void load();
    return () => controller.abort();
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    try {
      const response = await fetch("/api/config/agent", {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ agentId: agentId.trim() }),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) throw new Error(data?.error || "生成 Agent 令牌失败");
      const { token, ...current } = data as CloudAgentSettings & { token: string };
      setSettings(current);
      setAgentId(current.agentId);
      setNewToken(token);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-4">
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {!settings && !error && <p className="text-sm text-muted-foreground">加载中…</p>}
      {settings && (
        <form onSubmit={save} className="space-y-4 rounded-lg border bg-card p-5">
          <label className="block max-w-sm space-y-2 text-sm">
            <span>Agent 标识</span>
            <Input value={agentId} required maxLength={64} disabled={saving} autoComplete="off"
              onChange={(event) => setAgentId(event.target.value)} />
          </label>
          <p className="text-sm text-muted-foreground">
            {settings.source === "environment" ? "当前使用启动时配置的令牌。" : settings.configured ? "令牌已配置。" : "尚未生成令牌。"}
            {settings.configured && "更换令牌后，在笔记本更新 Agent 的令牌并重启。"}
          </p>
          <Button disabled={saving}>{saving ? "生成中…" : settings.configured ? "更换令牌" : "生成令牌"}</Button>
          {newToken && (
            <label className="block space-y-2 text-sm">
              <span>新令牌仅在本次显示，复制到笔记本的 <code>ECHO_EVAL_AGENT_TOKEN</code>。</span>
              <Input value={newToken} readOnly className="font-mono" onFocus={(event) => event.target.select()} />
            </label>
          )}
        </form>
      )}
    </div>
  );
}
