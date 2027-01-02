"use client";

import { useRef, useState } from "react";
import Link from "next/link";
import { ListPlus, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import { dispatchAoiDotsTask, type AoiDotsTaskDispatchResponse } from "@/lib/aoidots-api";

export const TASK_DISPATCH_TOGGLE_ID = "aoidots-task-dispatch-toggle";

/** 入力欄ツールバーに置く「既存Taskを着手」の開閉ボタン。フォーム本体は part="form" 側に描画する。 */
export function AoiDotsTaskDispatchToggle({ open, onOpenChange, disabled }: { open: boolean; onOpenChange: (open: boolean) => void; disabled?: boolean }) {
  return <Button id={TASK_DISPATCH_TOGGLE_ID} type="button" variant="ghost" size="sm" className="h-7 gap-1.5 px-1.5 text-xs text-muted-foreground" aria-expanded={open} aria-controls="aoidots-task-dispatch-form" disabled={disabled} onClick={() => onOpenChange(!open)}>
    <ListPlus className="size-3.5" aria-hidden="true" />既存Taskを着手<ChevronDown className={"size-3 transition-transform " + (open ? "rotate-180" : "")} aria-hidden="true" />
  </Button>;
}

/**
 * 既存 Task を AoiDots の Job として着手する。
 * open / onOpenChange を渡すと開閉を呼び出し側が持ち（ボタンは AoiDotsTaskDispatchToggle）、
 * 閉じている間も入力途中の値は保持する。
 */
export function AoiDotsTaskDispatch({ sessionId, disabled, onStarted, open: controlledOpen, onOpenChange, className = "shrink-0 pb-1" }: {
  sessionId: string | null;
  disabled?: boolean;
  onStarted: () => void;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}) {
  const [localOpen, setLocalOpen] = useState(false);
  const controlled = controlledOpen !== undefined;
  const open = controlled ? controlledOpen : localOpen;
  const setOpen = (value: boolean) => { if (controlled) onOpenChange?.(value); else setLocalOpen(value); };
  const [taskId, setTaskId] = useState("");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AoiDotsTaskDispatchResponse | null>(null);
  const pending = useRef<{ signature: string; key: string } | null>(null);
  const inFlight = useRef(false);

  async function start() {
    if (!sessionId || disabled || inFlight.current || !taskId.trim() || !title.trim() || !content.trim()) return;
    const payload = { task_id: taskId.trim(), title: title.trim(), content, session_id: sessionId };
    const signature = JSON.stringify(payload);
    if (pending.current?.signature !== signature) {
      pending.current = { signature, key: crypto.randomUUID() };
    }
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const accepted = await dispatchAoiDotsTask({ ...payload, client_message_id: pending.current.key });
      setResult(accepted);
      setTaskId("");
      setTitle("");
      setContent("");
      pending.current = null;
      onStarted();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Jobを開始できませんでした");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  const field = "w-full rounded-[6px] border border-input bg-background px-2 py-1 text-xs focus-visible:border-ring focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring/40";
  const form = open && <form id="aoidots-task-dispatch-form" aria-label="既存Taskを着手" className="space-y-1.5"
    onSubmit={(event) => { event.preventDefault(); void start(); }}
    onKeyDown={(event) => {
      if (event.key !== "Escape" || event.nativeEvent.isComposing || !controlled) return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      document.getElementById(TASK_DISPATCH_TOGGLE_ID)?.focus();
    }}>
    <div className="grid gap-1.5 sm:grid-cols-[12rem_minmax(0,1fr)]">
      <input aria-label="着手するTask ID" placeholder="Task ID" className={field} value={taskId} onChange={(event) => setTaskId(event.target.value)} disabled={busy} required />
      <input aria-label="仕事のタイトル" placeholder="仕事のタイトル" className={field} value={title} onChange={(event) => setTitle(event.target.value)} disabled={busy} required maxLength={300} />
    </div>
    <textarea aria-label="作業指示" placeholder="作業指示" className={field + " resize-y"} rows={3} value={content} onChange={(event) => setContent(event.target.value)} disabled={busy} required />
    <div className="flex flex-wrap items-center gap-2">
      <Button type="submit" size="sm" disabled={disabled || busy || !sessionId || !taskId.trim() || !title.trim() || !content.trim()}>
        {busy ? "開始中…" : "Jobを開始"}
      </Button>
      {controlled && <Button type="button" size="sm" variant="ghost" onClick={() => { setOpen(false); document.getElementById(TASK_DISPATCH_TOGGLE_ID)?.focus(); }}>閉じる</Button>}
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  </form>;
  const notice = result && <p role="status" data-testid="aoidots-task-dispatch-result" className="text-xs">
    Job登録済み: {result.status} · <Link className="text-primary underline" href={"/operations/jobs/" + encodeURIComponent(result.job_id)}>{result.job_id}</Link>
  </p>;

  if (controlled) {
    if (!open) return null;
    return <section className={className}>{form}{notice}</section>;
  }
  return <section className={className}>
    <Button type="button" variant="ghost" size="sm" className="h-7 gap-1.5 px-1.5 text-xs text-muted-foreground" aria-expanded={open} onClick={() => setOpen(!open)}>
      <ListPlus className="size-3.5" aria-hidden="true" />既存Taskを着手<ChevronDown className={"size-3 " + (open ? "rotate-180" : "")} aria-hidden="true" />
    </Button>
    {open && <div className="pb-1">{form}{notice}</div>}
  </section>;
}
