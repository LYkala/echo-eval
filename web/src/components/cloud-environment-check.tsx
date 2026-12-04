"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Activity, ListChecks, RefreshCw } from "lucide-react";
import { CloudDeviceSelect, selectedCloudDevice, useCloudDevices } from "@/components/cloud-device-select";
import { PageHeading } from "@/components/page-heading";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { AgentEnvCheck } from "@/lib/agent-env-check";
import type { CloudAgentDevice } from "@/lib/cloud-agent-config";

type CheckResult = Pick<AgentEnvCheck, "items" | "error"> & {
  status: AgentEnvCheck["status"] | "submitting";
};

type CheckInput = {
  device: Pick<CloudAgentDevice, "agentId" | "name">;
  result: CheckResult;
};

async function requestCheck(url: string, init: RequestInit): Promise<AgentEnvCheck> {
  const response = await fetch(url, { cache: "no-store", ...init });
  const data = (await response.json().catch(() => null)) as AgentEnvCheck | null;
  if (!response.ok) throw new Error(data?.error || ("环境检查请求失败（HTTP " + response.status + "）"));
  if (!data?.id || !["queued", "running", "completed", "error"].includes(data.status)) {
    throw new Error("服务返回的检查状态无效。");
  }
  return data;
}

function busyStatus(status: CheckResult["status"] | undefined) {
  return status === "submitting" || status === "queued" || status === "running";
}

export function CloudEnvironmentCheck() {
  const { devices, loadError } = useCloudDevices();
  const [pickedAgentId, setPickedAgentId] = useState("");
  const [check, setCheck] = useState<CheckInput | null>(null);
  const pendingCheck = useRef<AbortController | null>(null);

  useEffect(() => () => pendingCheck.current?.abort(), []);

  const online = loadError ? [] : (devices ?? []).filter(({ enabled, online }) => enabled && online);
  const supported = online.filter(({ envCheckSupported }) => envCheckSupported);
  const selected = selectedCloudDevice(supported, pickedAgentId);
  const status = check?.result.status;
  const checking = busyStatus(status);
  const items = check?.result.items ?? [];
  const requiredFailed = items.some(({ ok, required }) => !ok && required);

  const deviceHelp = loadError ? "无法读取设备状态，正在重试。"
    : !devices ? "正在读取设备…"
      : !online.length ? "暂无在线且已启用的设备。"
        : !supported.length ? "请更新在线设备的 Agent 以支持环境检查。"
          : pickedAgentId && !selected ? "原来选择的设备已不可用，请重新选择。"
            : !selected ? "请选择要检查的设备。" : "";
  const progress = status === "submitting" ? "正在提交检查请求…"
    : status === "queued" ? "等待所选设备领取检查…"
      : status === "running" ? "现场 Agent 正在执行检查…"
        : status === "completed" ? "检查已完成。"
          : status === "error" ? "检查未能完成。" : "对所选设备发起检查，结果会显示在这里。";

  async function startCheck(device: CloudAgentDevice) {
    if (pendingCheck.current) return;
    const controller = new AbortController();
    pendingCheck.current = controller;
    const { signal } = controller;
    const { agentId, name } = device;
    const subject = { agentId, name };
    setPickedAgentId(agentId);
    setCheck({ device: subject, result: { status: "submitting" } });
    try {
      let report = await requestCheck("/api/env/agent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agentId }),
        signal,
      });
      const id = report.id;
      const query = new URLSearchParams({ agentId, id });
      while (!signal.aborted) {
        if (report.agentId !== agentId || report.id !== id) throw new Error("服务返回的检查记录与所选设备不符。");
        setCheck({ device: subject, result: report });
        if (!busyStatus(report.status)) break;
        await new Promise<void>((resolve) => window.setTimeout(resolve, 1000));
        if (!signal.aborted) report = await requestCheck("/api/env/agent?" + query.toString(), { signal });
      }
    } catch (error) {
      if (!signal.aborted) {
        setCheck({ device: subject, result: { status: "error", error: error instanceof Error ? error.message : "环境检查失败。" } });
      }
    } finally {
      pendingCheck.current = null;
    }
  }

  return (
    <div className="max-w-4xl animate-rise space-y-6">
      <PageHeading
        icon={Activity}
        title="环境检查"
        description="让所选设备上的 Agent 检查 S50 连接和现场工具。"
      />
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2"><ListChecks aria-hidden="true" className="size-4 text-primary" />检查结果</CardTitle>
            {checking ? <Badge variant="running">{status === "queued" ? "排队中" : "检查中"}</Badge>
              : status === "error" ? <Badge variant="fail">检查中断</Badge>
                : status === "completed" ? (
                  <Badge variant={requiredFailed ? "fail" : "pass"}>
                    {requiredFailed ? "必需项未通过" : "必需项通过"}
                  </Badge>
                ) : <Badge variant="secondary">等待开始</Badge>}
          </div>
          <CardDescription aria-live="polite">{progress}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <CloudDeviceSelect
            id="env-agent"
            label="检查设备"
            devices={online}
            value={selected?.agentId ?? ""}
            disabled={checking || !supported.length}
            checkSupport
            help={deviceHelp}
            onChange={setPickedAgentId}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={checking || !selected} onClick={() => { if (selected) void startCheck(selected); }}>
              <RefreshCw className="size-4" aria-hidden="true" />
              {checking ? "检查中…" : check && check.device.agentId === selected?.agentId ? "重新检查" : "开始检查"}
            </Button>
            <Button asChild variant="outline"><Link href="/agents">设备管理</Link></Button>
          </div>
          {check ? (
            <div className="space-y-3 border-t pt-4">
              <p className="break-words text-sm">
                <span className="font-medium">本次检查设备</span>{" "}{check.device.name}
                {check.device.name !== check.device.agentId ? <span className="ml-2 font-mono text-xs text-muted-foreground">{check.device.agentId}</span> : null}
              </p>
              {check.result.error ? <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{check.result.error}</p> : null}
              {items.length ? (
                <ul className="divide-y rounded-lg border" aria-label="检查明细">
                  {items.map(({ key, label, detail, ok, required }) => (
                    <li key={key} className="flex items-start justify-between gap-3 px-3.5 py-3 text-sm sm:px-4">
                      <div className="min-w-0">
                        <p className="font-semibold">{label}<span className="ml-2 text-xs font-normal text-muted-foreground">{required ? "必需" : "可选"}</span></p>
                        {detail ? <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">{detail}</p> : null}
                      </div>
                      <Badge variant={ok ? "pass" : required ? "fail" : "outline"}>{ok ? "通过" : "失败"}</Badge>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
