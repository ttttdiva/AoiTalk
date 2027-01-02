"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { observeElementRect, useVirtualizer } from "@tanstack/react-virtual";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { withBasePath } from "@/lib/base-path";
import { fieldValueToDraft } from "./docs-utils";
import type { DocsAttachment, DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "./types";
import type { DocsApiFetch } from "./docs-workspace-shared";

export type CardDensity = "compact" | "large";
type CardNode = DocsNode & { cover?: { attachment_id: string; mime_type: string | null } | null };
type Neighborhood = { nodes?: DocsNode[]; attachments?: DocsAttachment[]; next_cursor?: string | null };

export function DocsCardGrid({ nodes, fields, values, tagsFor, titleFor, apiFetch, onOpenNode, density, onDensityChange, renderExtra }: {
  nodes: CardNode[]; fields: DocsField[]; values: DocsFieldValue[];
  tagsFor: (id: string) => DocsSupertag[]; titleFor: (node: DocsNode) => string;
  apiFetch: DocsApiFetch; onOpenNode: (id: string) => void;
  density: CardDensity; onDensityChange: (density: CardDensity) => void; renderExtra?: (node: DocsNode) => ReactNode;
}) {
  const [selected, setSelected] = useState<CardNode | null>(null);
  const [images, setImages] = useState<DocsAttachment[]>([]);
  const [index, setIndex] = useState(0);
  const [loading, setLoading] = useState(false);
  const [covers, setCovers] = useState<Record<string, string>>({});
  const scrollRef = useRef<HTMLDivElement>(null);
  const columns = density === "large" ? 2 : 3;
  const rows = Math.ceil(nodes.length / columns);
  const virtualizer = useVirtualizer({ count: rows, getScrollElement: () => scrollRef.current,
    estimateSize: () => density === "large" ? 350 : 260, overscan: 3,
    initialRect: { width: 0, height: 512 },
    observeElementRect: (instance, callback) => observeElementRect(instance, (rect) => callback(rect.height > 0 ? rect : { ...rect, height: 512 })),
  });
  useEffect(() => {
    if (!selected) return;
    let active = true;
    setLoading(true); setImages([]); setIndex(0);
    void (async () => {
      const ids = [selected.id];
      const seen = new Set(ids);
      for (let i = 0; i < ids.length; i++) {
        let cursor: string | null = null;
        do {
          const page: Neighborhood = await apiFetch<Neighborhood>(`/api/docs/nodes/${ids[i]}/children?limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`);
          for (const child of page.nodes ?? []) if (!seen.has(child.id)) { seen.add(child.id); ids.push(child.id); }
          cursor = page.next_cursor ?? null;
        } while (cursor);
      }
      const details = await Promise.all(ids.map((id) => apiFetch<Neighborhood>(`/api/docs/nodes/${id}/details`)));
      if (active) setImages(details.flatMap((item) => [...(item.attachments ?? [])].sort((a, b) =>
        (a.sort_order ?? Infinity) - (b.sort_order ?? Infinity) || (a.created_at ?? "").localeCompare(b.created_at ?? ""),
      )).filter((item) => item.mime_type?.startsWith("image/")));
    })().catch((error) => { if (active) toast.error(error instanceof Error ? error.message : "画像を読み込めませんでした"); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [apiFetch, selected]);
  const prompt = useMemo(() => {
    if (!selected) return "";
    const field = fields.find((item) => item.field_type === "long_text" && item.options_json?.verbatim === true && values.some((v) => v.node_id === selected.id && v.field_id === item.id && fieldValueToDraft(v)));
    return field ? fieldValueToDraft(values.find((v) => v.node_id === selected.id && v.field_id === field.id)) : "";
  }, [selected, fields, values]);
  const current = images[index];
  return <div>
    <div className="mb-2 flex justify-end gap-1" aria-label="カードの密度">
      {([['compact', '一覧（小）'], ['large', '大']] as const).map(([value, label]) => <Button key={value} type="button" variant={density === value ? "secondary" : "ghost"} size="sm" aria-pressed={density === value} onClick={() => onDensityChange(value)}>{label}</Button>)}
    </div>
    <div ref={scrollRef} className="max-h-[32rem] overflow-auto">
      <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map((row) => <div key={row.key} data-index={row.index} ref={virtualizer.measureElement} className="absolute left-0 top-0 grid w-full gap-2 pb-2" style={{ transform: `translateY(${row.start}px)`, gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
          {nodes.slice(row.index * columns, (row.index + 1) * columns).map((node) => {
            const title = titleFor(node); const cover = covers[node.id] ?? node.cover?.attachment_id;
            const chips = values.filter((v) => v.node_id === node.id).flatMap((v) => { const field = fields.find((f) => f.id === v.field_id && (f.field_type === "text" || f.field_type === "options")); const value = fieldValueToDraft(v).trim(); return field && value && value.length <= 80 ? [`${field.name}: ${value}`] : []; }).slice(0, 3);
            return <article key={node.id} className="min-w-0 overflow-hidden rounded-md border bg-card text-xs">
              <button type="button" aria-label={`${title} の画像を開く`} onClick={() => setSelected(node)} className="flex aspect-[4/3] w-full items-center justify-center overflow-hidden bg-muted text-4xl text-muted-foreground">
                {cover ? <img src={withBasePath(`/api/python-proxy/api/docs/attachments/${encodeURIComponent(cover)}/thumbnail?w=320`)} alt={title} className="size-full object-cover" /> : (title.trim().charAt(0) || "?")}
              </button>
              <div className="space-y-1 p-2"><div className="flex items-center gap-1"><button type="button" onClick={() => onOpenNode(node.id)} className="block min-w-0 flex-1 truncate text-left font-medium hover:underline">{title}</button>{renderExtra?.(node)}</div>
                <p className="line-clamp-2 text-muted-foreground">{node.description}</p>
                <div className="flex flex-wrap gap-1">{tagsFor(node.id).map((tag) => <span key={tag.id} className="rounded bg-muted px-1">#{tag.name}</span>)}{chips.map((chip) => <span key={chip} className="rounded bg-muted px-1">{chip}</span>)}</div>
              </div>
            </article>;
          })}
        </div>)}
      </div>
    </div>
    <Dialog open={selected !== null} onOpenChange={(open) => { if (!open) setSelected(null); }}><DialogContent showCloseButton className="max-h-[90vh] overflow-auto sm:max-w-4xl"><DialogHeader><DialogTitle>{selected ? titleFor(selected) : "画像"}</DialogTitle></DialogHeader>
      {current ? <img src={withBasePath(`/api/docs/attachments/${encodeURIComponent(current.id)}`)} alt={String(current.metadata?.alt_text || current.metadata?.caption || current.file_name)} className="mx-auto max-h-[65vh] max-w-full object-contain" /> : <p>{loading ? "読み込み中…" : "画像はありません"}</p>}
      <div className="flex flex-wrap items-center gap-2"><Button type="button" variant="outline" disabled={index <= 0} onClick={() => setIndex(index - 1)}>前へ</Button><span>{images.length ? `${index + 1} / ${images.length}` : "0 / 0"}</span><Button type="button" variant="outline" disabled={index >= images.length - 1} onClick={() => setIndex(index + 1)}>次へ</Button>
        {prompt ? <Button type="button" variant="outline" onClick={() => void navigator.clipboard.writeText(prompt).then(() => toast.success("コピーしました")).catch(() => toast.error("コピーできませんでした"))}>プロンプトをコピー</Button> : null}
        <Button type="button" variant="outline" onClick={() => { if (selected) { onOpenNode(selected.id); setSelected(null); } }}>ノードを開く</Button>
        <Button type="button" variant="outline" disabled={!current || selected?.permission === "read"} onClick={() => { if (!selected || !current) return; void apiFetch(`/api/docs/nodes/${selected.id}`, { method: "PATCH", body: JSON.stringify({ display_props: { ...selected.display_props, cover_attachment_id: current.id } }) }).then(() => { setCovers((old) => ({ ...old, [selected.id]: current.id })); toast.success("カバーを変更しました"); }).catch((error) => toast.error(error instanceof Error ? error.message : "カバーを変更できませんでした")); }}>カバーにする</Button>
      </div>
    </DialogContent></Dialog>
  </div>;
}
