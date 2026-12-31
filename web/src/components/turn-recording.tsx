"use client";

import { useRef, useState } from "react";
import type { recordingDetails } from "@/lib/voice-recording";

type Range = { start: number; end: number };
type Props = {
  src?: string;
  turn: number;
  preload: "metadata" | "none";
  details: ReturnType<typeof recordingDetails>;
};

function seconds(ms: number) {
  return (ms / 1000).toFixed(3).replace(/\.?0+$/, "");
}

export function TurnRecording({ src, turn, preload, details }: Props) {
  const audio = useRef<HTMLAudioElement>(null);
  const stopAt = useRef<number | null>(null);
  const [message, setMessage] = useState("");
  const { reply, environment } = details ?? {};

  function listen({ start, end }: Range, context: number) {
    const player = audio.current;
    if (!player) return;
    function failed() {
      stopAt.current = null;
      setMessage("无法自动定位，请用播放器手动回听。");
    }
    if (Number.isFinite(player.duration) && start >= player.duration * 1000) return failed();
    setMessage("");
    try {
      // All offsets refer to this turn's microphone, never the mixed prompt or screen recording.
      stopAt.current = (end + context) / 1000;
      player.currentTime = Math.max(0, start - context) / 1000;
      void player.play().catch(failed);
    } catch { failed(); }
  }

  function link(range: Range, nearby = false) {
    const time = seconds(range.start) + "–" + seconds(range.end) + " 秒";
    return src ? <button type="button" className="font-medium text-primary underline-offset-2 hover:underline"
      onClick={() => listen(range, nearby ? 400 : 0)}>{nearby ? "回听附近" : "回听"} {time}</button>
      : <span>{time}</span>;
  }

  return <>
    {src ? <audio ref={audio} className="w-full" controls preload={preload}
      aria-label={`第 ${turn} 轮录音`} src={src}
      onTimeUpdate={e => {
        if (stopAt.current !== null && e.currentTarget.currentTime >= stopAt.current) {
          stopAt.current = null;
          e.currentTarget.pause();
        }
      }}
      onPause={() => { stopAt.current = null; }}
      onError={() => setMessage("录音加载失败，请核对文件是否仍保留。")}
    /> : <p className="text-sm text-muted-foreground">暂无本轮录音</p>}
    {message && <p role="status" className="text-xs text-muted-foreground">{message}</p>}
    {details && <div className="divide-y rounded-md border px-3 text-xs leading-5 tabular-nums">
      {reply && <section className="space-y-1 py-2">
        <div className="flex flex-wrap items-center gap-x-3">
          <h5 className="font-semibold">{reply.status}</h5>
          <span>{reply.capture} · {reply.ending}</span>
          {reply.range && link(reply.range)}
          {!reply.range && reply.onset != null && <span>
            首音 {seconds(reply.onset)} 秒
            {src && <button type="button" className="ml-2 font-medium text-primary hover:underline"
              onClick={() => listen({ start: reply.onset!, end: reply.onset! + 800 }, 400)}>回听首音附近</button>}
          </span>}
        </div>
        {reply.range && <p className="text-muted-foreground">
          录音跨度 {reply.span} ms
          {reply.active != null && <> · 估计有声 {reply.active} ms</>}
          {reply.tail != null && <> · 估计尾静音 {reply.tail} ms</>}
        </p>}
        {reply.reason && <p className="break-words">{reply.reason}</p>}
        {reply.intervals.length > 1 && <details>
          <summary className="cursor-pointer text-primary">查看区间内的有声时段</summary>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {reply.intervals.map((range, i) => <span key={i}>{link(range)}</span>)}
          </div>
        </details>}
      </section>}
      {environment && <section className="space-y-1 py-2">
        <div className="flex flex-wrap gap-x-3">
          <h5 className={environment.warning ? "font-semibold text-amber-700 dark:text-amber-400" : "font-semibold"}>
            现场环境 · {environment.status}
          </h5>
          {environment.noise != null && <span>底噪 {environment.noise} dBFS</span>}
          {environment.question != null && <span>问句 {environment.question} dBFS</span>}
          {environment.contrast != null && <span>问句与底噪电平差 {environment.contrast} dB</span>}
          {environment.clipped != null && <span>输入触顶占比 {environment.clipped}%</span>}
        </div>
        {environment.reason && <p className="break-words text-muted-foreground">{environment.reason}</p>}
        {environment.events.length > 0 && <ul className="space-y-1">
          {environment.events.map(({ label, advice, range }, i) => <li key={i} className="flex flex-wrap gap-x-3 break-words">
            <span className="font-medium">{label}</span>
            {link(range, true)}
            {advice && <span className="text-muted-foreground">{advice}</span>}
          </li>)}
        </ul>}
      </section>}
    </div>}
  </>;
}
