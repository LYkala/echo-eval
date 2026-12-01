"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Recording = { id: string; name: string; duration: number; uploadedAt: string };

export default function WakeAudioPage() {
  const [items, setItems] = useState<Recording[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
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
    <div className="animate-rise max-w-4xl space-y-6">
      <header>
        <h1 className="font-display text-3xl font-semibold">唤醒语音管理</h1>
        <p className="mt-2 text-sm text-muted-foreground">每次唤醒从已上传的录音随机选择一条。</p>
      </header>
      <form onSubmit={upload} className="flex flex-wrap items-end gap-3 rounded-lg border bg-card p-4">
        <label className="min-w-0 flex-1 space-y-2 text-sm">
          <span>唤醒录音</span>
          <Input ref={input} type="file" required accept=".wav,.mp3,.m4a,.aac,.ogg,.flac,.webm" />
        </label>
        <Button disabled={busy}>{busy ? "上传中…" : "上传录音"}</Button>
      </form>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <ul className="divide-y rounded-lg border bg-card">
        {items.map((item) => (
          <li key={item.id} className="flex flex-wrap items-center gap-4 px-4 py-3">
            <div className="min-w-40 flex-1">
              <p className="break-all font-medium">{item.name}</p>
              <p className="mt-1 text-xs text-muted-foreground">{item.duration.toFixed(2)} 秒</p>
            </div>
            <audio controls preload="none" src={`/api/wake-audio?id=${item.id}`} aria-label={`试听 ${item.name}`} />
            <Button variant="outline" size="sm" onClick={() => void remove(item)}>删除</Button>
          </li>
        ))}
        {!items.length && <li className="px-4 py-5 text-sm text-muted-foreground">{loading ? "加载中…" : "尚无唤醒录音"}</li>}
      </ul>
    </div>
  );
}
