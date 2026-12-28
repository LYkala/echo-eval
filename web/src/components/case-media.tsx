"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight, Film, Images, Mic } from "lucide-react";
import { Button } from "@/components/ui/button";

export function CaseMedia({
  audios,
  frames,
  video,
  modelFrames,
  frameLabels,
}: {
  audios: { name: string; url: string }[];
  frames: string[];
  video?: { name: string; url: string } | null;
  modelFrames?: string[];
  frameLabels?: Record<string, string>;
}) {
  const [idx, setIdx] = useState(0);
  const frame = frames[idx] || frames[0];
  const frameName = frame ? new URLSearchParams(frame.split("?")[1]).get("file")?.split("/").at(-1) : undefined;
  const submittedFrame = frameName != null && modelFrames?.includes(frameName);

  return (
    <div className="space-y-4">
      <div className={video && frame ? "grid min-w-0 gap-4 xl:grid-cols-2" : "grid min-w-0 gap-4"}>
        {video ? (
          <div className="min-w-0 overflow-hidden rounded-xl border bg-muted/50">
            <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm">
              <span className="inline-flex items-center gap-2 font-medium"><Film className="size-4 text-primary" aria-hidden="true" />设备录屏</span>
              <span className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{video.name}</span>
            </div>
            <video
              controls
              preload="none"
              poster={frames[0]}
              src={video.url}
              className="aspect-video max-h-[420px] w-full bg-slate-950 object-contain"
              // Range-enabled /api/artifacts allows seeking in Chromium/Edge
            />
          </div>
        ) : null}
        {frame ? (
          <div className="min-w-0 overflow-hidden rounded-xl border bg-muted/50">
            <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="inline-flex items-center gap-2 font-medium"><Images className="size-4 text-primary" aria-hidden="true" />截帧</span>
                {frameName && frameLabels?.[frameName] && <span className="text-xs text-muted-foreground">{frameLabels[frameName]}</span>}
                {modelFrames && <span className="text-xs text-muted-foreground">送模 {modelFrames.length}/{frames.length} 张</span>}
                {submittedFrame && <span className="text-xs font-medium text-primary">当前帧已送模</span>}
              </div>
              {frames.length > 1 ? (
                <div className="flex items-center gap-1">
                  <Button type="button" size="sm" variant="ghost" aria-label="上一帧" className="size-7 p-0" disabled={idx === 0} onClick={() => setIdx((v) => Math.max(0, v - 1))}>
                    <ChevronLeft className="size-4" aria-hidden="true" />
                  </Button>
                  <span className="min-w-[3.5rem] text-center text-xs tabular-nums text-muted-foreground" aria-live="polite">
                    {Math.min(idx + 1, frames.length)} / {frames.length}
                  </span>
                  <Button type="button" size="sm" variant="ghost" aria-label="下一帧" className="size-7 p-0" disabled={idx >= frames.length - 1} onClick={() => setIdx((v) => Math.min(frames.length - 1, v + 1))}>
                    <ChevronRight className="size-4" aria-hidden="true" />
                  </Button>
                </div>
              ) : null}
            </div>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={frame} alt={`设备截图 ${idx + 1}`} className="aspect-video max-h-[420px] w-full bg-slate-950 object-contain" />
          </div>
        ) : null}
      </div>
      {!video && !frame ? <p className="text-sm text-muted-foreground">暂无录屏和截帧</p> : null}

      {audios.length ? (
        <details className="rounded-lg border bg-muted/50">
          <summary className="cursor-pointer px-3 py-3 text-sm font-medium marker:text-primary">
            <span className="ml-1 inline-flex items-center gap-2"><Mic className="size-4 text-primary" aria-hidden="true" />步骤音频 <span className="text-xs text-muted-foreground">{audios.length}</span></span>
          </summary>
          <ul className="grid gap-2 px-3 pb-3 lg:grid-cols-2">
            {audios.map((a) => (
              <li key={a.name} className="min-w-0 rounded-lg border bg-card p-2.5">
                <p className="mb-1 text-xs text-muted-foreground [overflow-wrap:anywhere]">{a.name}</p>
                <audio controls preload="none" src={a.url} className="h-9 w-full" />
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
