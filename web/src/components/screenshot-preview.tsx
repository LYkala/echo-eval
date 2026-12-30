"use client";

import Image from "next/image";
import { Maximize2, X } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";

export function ScreenshotPreview({ src, label, compact = false }: { src: string; label: string; compact?: boolean }) {
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const [open, setOpen] = useState(false);

  return (
    <>
      <button
        ref={trigger}
        type="button"
        aria-haspopup="dialog"
        aria-label={`放大查看${label}`}
        onClick={() => {
          dialog.current?.showModal();
          setOpen(true);
        }}
        className={compact ? "inline-flex items-center gap-1 rounded-sm text-sm text-primary underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-ring" :
          "group relative block w-full cursor-zoom-in overflow-hidden rounded-lg border bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"}
      >
        {compact ? <><Maximize2 className="size-3" aria-hidden="true" />{label}</> : <>
        <Image unoptimized src={src} alt={label} width={1920} height={1200} className="block h-auto w-full" />
        <span className="absolute right-2 top-2 rounded-md border bg-card/95 p-1.5 text-muted-foreground shadow-sm group-hover:text-primary" aria-hidden="true">
          <Maximize2 className="size-4" />
        </span>
        </>}
      </button>
      <dialog
        ref={dialog}
        aria-labelledby={titleId}
        onClick={(event) => {
          if (event.target === event.currentTarget) event.currentTarget.close();
        }}
        onClose={() => {
          setOpen(false);
          trigger.current?.focus({ preventScroll: true });
        }}
        className="fixed inset-0 m-auto max-h-[94dvh] w-[min(94vw,90rem)] max-w-none overflow-auto overscroll-contain rounded-xl border bg-card p-0 text-card-foreground shadow-2xl backdrop:bg-slate-950/80"
      >
        <header className="flex items-center justify-between gap-3 border-b px-3 py-2 sm:px-4">
          <h2 id={titleId} className="min-w-0 break-words text-sm font-semibold">{label}</h2>
          <Button type="button" variant="ghost" size="sm" className="size-9 shrink-0 p-0" aria-label="关闭图片预览" onClick={() => dialog.current?.close()}>
            <X className="size-5" aria-hidden="true" />
          </Button>
        </header>
        {open && (
          <Image
            unoptimized
            loading="eager"
            src={src}
            alt={label}
            width={1920}
            height={1200}
            className="block h-auto max-h-[calc(94dvh-3.5rem)] w-full bg-slate-950 object-contain"
          />
        )}
      </dialog>
    </>
  );
}
