"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";

function downloadFilename(response: Response, jobId: string) {
  const disposition = response.headers.get("Content-Disposition") || "";
  const encodedName = /filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1];
  if (encodedName) {
    try {
      return decodeURIComponent(encodedName);
    } catch {
      // Use the response type when the filename is malformed.
    }
  }
  const extension = response.headers.get("Content-Type")?.includes("text/csv") ? "csv" : "xlsx";
  return `${jobId}-评测结果.${extension}`;
}

export function RunExportButton({ jobId }: { jobId: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`/api/runs/${encodeURIComponent(jobId)}/export`, { cache: "no-store" });
      if (!response.ok) {
        const payload = await response.json().catch(() => null) as { error?: string } | null;
        throw new Error(payload?.error || `导出失败（HTTP ${response.status}）`);
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = downloadFilename(response, jobId);
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-end gap-1">
      <Button type="button" size="sm" disabled={busy} aria-busy={busy} onClick={() => void download()}>
        <Download className="h-4 w-4" aria-hidden="true" />
        {busy ? "正在导出…" : "导出结果"}
      </Button>
      {error ? <p role="alert" className="max-w-xs text-right text-xs text-destructive">{error}</p> : null}
    </div>
  );
}
