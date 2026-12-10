"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { JobRerunMode } from "@/lib/jobs";

const labels: Record<JobRerunMode, string> = {
  case: "重跑本条",
  non_success: "重跑全部非成功用例",
  pending: "重跑未执行用例",
  failed: "重跑失败用例",
  error: "重跑错误用例",
};

export function RunRerunControls({
  jobId,
  caseId,
  mode = caseId ? "case" : "non_success",
  disabled,
}: {
  jobId: string;
  caseId?: string;
  mode?: JobRerunMode;
  disabled?: boolean;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  async function rerun() {
    if (busy || disabled) return;
    const scope = mode === "case" ? `重新执行用例 ${caseId}` : labels[mode];
    const details = mode === "non_success" ? "范围包括失败、错误、跳过、已停止和未执行的用例。"
      : mode === "pending" ? "范围为原任务中尚未开始执行的用例。已中断的多轮用例可单独重跑。" : "";
    if (!window.confirm(`${scope}？${details}重跑结果将覆盖对应的历史结果。`)) return;
    setBusy(true);
    setMsg("");
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(jobId)}/rerun`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, caseId }),
      });
      const data = (await res.json()) as { error?: string };
      if (!res.ok) throw new Error(data.error || "重跑失败");
      setMsg("已开始重跑（覆盖历史）");
      router.refresh();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="inline-flex flex-col items-end gap-1">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy || disabled}
        onClick={() => void rerun()}
      >
        {busy ? "重跑中…" : labels[mode]}
      </Button>
      {msg ? <span className="max-w-[14rem] text-right text-xs text-muted-foreground">{msg}</span> : null}
    </span>
  );
}
