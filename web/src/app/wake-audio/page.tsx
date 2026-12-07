"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";
import { AudioLines, FileAudio, FolderOpen, Mic, Trash2, Upload } from "lucide-react";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

type Recording = { id: string; name: string; duration: number; uploadedAt: string };

export default function WakeAudioPage() {
  const [items, setItems] = useState<Recording[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [fileName, setFileName] = useState("");
  const input = useRef<HTMLInputElement>(null);

  async function refresh() {
    const response = await fetch("/api/wake-audio", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "无法读取唤醒录音");
    setItems(data.items);
  }

  useEffect(() => {
    refresh().catch((err: Error) => setError(err.message)).finally(() => setLoading(false));
  }, []);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const file = input.current?.files?.[0];
    if (!file) return;
    setBusy(true);
    setError("");
    try {
      const form = new FormData();
      form.set("file", file);
      const response = await fetch("/api/wake-audio", { method: "POST", body: form });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "上传失败");
      if (input.current) input.current.value = "";
      setFileName("");
      await refresh();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function remove(item: Recording) {
    if (!window.confirm(`删除唤醒录音「${item.name}」？`)) return;
    setError("");
    try {
      const response = await fetch(`/api/wake-audio?id=${encodeURIComponent(item.id)}`, { method: "DELETE" });
      if (!response.ok) throw new Error("删除失败");
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  }

  return (
    <div className="mx-auto max-w-[80rem] animate-rise space-y-6">
      <PageHeading icon={Mic} title="唤醒语音管理" description="语音模式开启唤醒时，优先随机播放一条已上传的录音。无可用录音时用 TTS 播放配置中的唤醒词。" />
      {error && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</p>}
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(17.5rem,0.82fr)_minmax(0,1.6fr)]">
        <Card>
          <div className="border-b px-5 py-4">
            <h2 className="flex items-center gap-2 text-base font-semibold"><Upload aria-hidden="true" className="size-4 text-primary" />上传录音</h2>
          </div>
          <CardContent className="pt-5">
            <form onSubmit={upload} className="space-y-4">
              <input
                ref={input}
                type="file"
                hidden
                accept=".wav,.mp3,.m4a,.aac,.ogg,.flac,.webm"
                onChange={(event) => setFileName(event.currentTarget.files?.[0]?.name || "")}
              />
              <div className="flex min-h-44 flex-col items-center justify-center gap-2.5 rounded-xl border border-dashed border-primary/25 bg-primary/[0.035] px-4 py-5 text-center">
                <span className="grid size-10 place-items-center rounded-xl bg-card text-primary shadow-sm" aria-hidden="true"><FileAudio className="size-5" /></span>
                <Button type="button" variant="outline" size="sm" aria-describedby="wake-formats" disabled={busy} onClick={() => input.current?.click()}>
                  <FolderOpen aria-hidden="true" className="size-4" />选择文件
                </Button>
                {fileName && <p className="w-full break-all text-sm font-medium" role="status">{fileName}</p>}
                <p id="wake-formats" className="text-xs leading-relaxed text-muted-foreground">WAV、MP3、M4A、AAC、OGG、FLAC、WebM，最大 20 MB</p>
              </div>
              <Button type="submit" disabled={busy || !fileName} className="w-full">
                <Upload aria-hidden="true" className="size-4" />{busy ? "上传中…" : "上传录音"}
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <div className="flex items-center justify-between gap-3 border-b px-5 py-4">
            <h2 className="flex items-center gap-2 text-base font-semibold"><AudioLines aria-hidden="true" className="size-4 text-primary" />录音库</h2>
            {items.length > 0 && <span className="text-xs tabular-nums text-muted-foreground">{items.length} 条录音</span>}
          </div>
          {items.length ? (
            <ul className="divide-y">
              {items.map((item) => (
                <li key={item.id} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-5 py-4">
                  <div className="flex min-w-0 items-center gap-3">
                    <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary" aria-hidden="true"><FileAudio className="size-4" /></span>
                    <div className="min-w-0">
                      <p className="break-all text-sm font-semibold">{item.name}</p>
                      <p className="mt-0.5 text-xs tabular-nums text-muted-foreground">{item.duration.toFixed(2)} 秒</p>
                    </div>
                  </div>
                  <Button variant="ghost" size="sm" className="justify-self-end text-destructive hover:bg-red-50 hover:text-destructive" onClick={() => void remove(item)}>
                    <Trash2 aria-hidden="true" className="size-4" />删除
                  </Button>
                  <audio controls preload="none" src={`/api/wake-audio?id=${item.id}`} aria-label={`试听 ${item.name}`} className="col-span-2 h-10 w-full min-w-0" />
                </li>
              ))}
            </ul>
          ) : (
            <div className="flex min-h-52 flex-col items-center justify-center gap-3 p-5 text-center" role="status">
              <span className="grid size-12 place-items-center rounded-2xl bg-secondary text-muted-foreground" aria-hidden="true"><AudioLines className="size-5" /></span>
              <p className="text-sm font-medium text-muted-foreground">{loading ? "加载录音中…" : "尚无唤醒录音"}</p>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
