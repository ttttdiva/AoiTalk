"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";

type ContactMedia = components["schemas"]["ContactMediaItem"];

function safeSourceUrl(value: string | null): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch { return null; }
}

export function ContactMediaPanel({ nodeId, canEdit }: { nodeId: string; canEdit: boolean }) {
  return <ContactMediaForNode key={nodeId} nodeId={nodeId} canEdit={canEdit} />;
}

function ContactMediaForNode({ nodeId, canEdit }: { nodeId: string; canEdit: boolean }) {
  const [items, setItems] = useState<ContactMedia[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [sharedAt, setSharedAt] = useState("");
  const [source, setSource] = useState("");
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");
  const [preserve, setPreserve] = useState(false);
  const [fileKey, setFileKey] = useState(0);
  const endpoint = withBasePath(`/api/python-proxy/api/docs/nodes/${encodeURIComponent(nodeId)}/contact-media`);

  useEffect(() => {
    const controller = new AbortController();
    void fetch(endpoint, { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("共有画像を読み込めませんでした。");
        const data = await response.json() as components["schemas"]["ContactMediaList"];
        setItems(data.items);
      })
      .catch(() => { if (!controller.signal.aborted) setError("共有画像を読み込めませんでした。"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [endpoint]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit || !file || busy || loading) return;
    if (source && !safeSourceUrl(source)) { setError("出典URLには http または https のURLを入力してください。"); return; }
    const body = new FormData();
    body.append("file", file);
    if (sharedAt) body.append("shared_at", new Date(sharedAt).toISOString());
    if (source) body.append("source_url", source);
    if (message) body.append("message", message);
    if (note) body.append("note", note);
    body.append("preserve_original", String(preserve));
    setBusy(true); setError("");
    try {
      const response = await fetch(endpoint, { method: "POST", credentials: "include", body });
      if (!response.ok) throw new Error();
      setFile(null); setFileKey((value) => value + 1);
      setSharedAt(""); setSource(""); setMessage(""); setNote("");
      // Fetch the canonical list after saving so ordering and server fields remain authoritative.
      const list = await fetch(endpoint, { credentials: "include", cache: "no-store" });
      if (!list.ok) throw new Error("保存しましたが一覧を更新できませんでした。再表示してください。");
      const data = await list.json() as { items: ContactMedia[] };
      setItems(data.items);
    } catch (reason) { setError(reason instanceof Error && reason.message ? reason.message : "共有画像を保存できませんでした。"); }
    finally { setBusy(false); }
  }

  const filtered = items.filter((item) => !query || [item.shared_at, item.source_url, item.message, item.note].some((value) => value?.toLocaleLowerCase().includes(query.toLocaleLowerCase())));
  return <section className="space-y-3" aria-label="共有画像">
    <div className="flex items-center gap-2"><h2 className="font-medium">共有画像</h2><HelpPopover label="共有画像">画像と共有日時、出典、メッセージを記録します。</HelpPopover></div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {canEdit && <form className="space-y-2 rounded border p-3" onSubmit={(event) => void submit(event)}>
      <label className="block text-sm">画像 <input key={fileKey} required type="file" accept="image/*" className="block w-full" onChange={(event) => setFile(event.target.files?.[0] ?? null)} /></label>
      <label className="block text-sm">共有日時 <input type="datetime-local" className="block rounded border bg-background p-1" value={sharedAt} onChange={(event) => setSharedAt(event.target.value)} /></label>
      <label className="block text-sm">出典URL <input type="url" className="block w-full rounded border bg-background p-1" value={source} onChange={(event) => setSource(event.target.value)} /></label>
      <label className="block text-sm">メッセージ <textarea className="block w-full rounded border bg-background p-1" value={message} onChange={(event) => setMessage(event.target.value)} /></label>
      <label className="block text-sm">メモ <textarea className="block w-full rounded border bg-background p-1" value={note} onChange={(event) => setNote(event.target.value)} /></label>
      <label className="flex items-center gap-2 text-sm"><Checkbox checked={preserve} onCheckedChange={setPreserve} />原本を保持</label>
      <Button type="submit" disabled={busy || loading || !file}>{busy ? "保存中…" : "画像を保存"}</Button>
    </form>}
    <label className="block text-sm">共有画像を検索 <input className="block w-full rounded border bg-background p-1" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
    {loading ? <p className="text-sm">読み込み中…</p> : filtered.length === 0 ? <p className="text-sm text-muted-foreground">{items.length ? "一致する画像はありません。" : "共有画像はありません。"}</p> : <ul className="space-y-3">{[...filtered].sort((a, b) => (b.shared_at ?? "").localeCompare(a.shared_at ?? "")).map((item) => {
      const url = safeSourceUrl(item.source_url);
      const imageUrl = withBasePath(`/api/python-proxy/api/docs/contact-media/${encodeURIComponent(item.id)}/file`);
      return <li key={item.id} className="space-y-1 rounded border p-3 text-sm break-words">
        <a href={imageUrl} target="_blank" rel="noopener noreferrer"><img src={imageUrl} alt="共有画像" className="max-h-64 max-w-full object-contain" /></a>
        <p>{item.shared_at ? new Date(item.shared_at).toLocaleString() : "日時不明"}</p>
        {url ? <a href={url} target="_blank" rel="noopener noreferrer" className="text-primary underline">出典: {item.source_url}</a> : item.source_url && <p>出典: {item.source_url}</p>}
        {item.message && <p className="whitespace-pre-wrap">{item.message}</p>}{item.note && <p className="whitespace-pre-wrap">{item.note}</p>}
      </li>;
    })}</ul>}
  </section>;
}
