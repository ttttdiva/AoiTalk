"use client";

import { useEffect, useState } from "react";
import { Input } from "@/components/ui/input";
import { withBasePath } from "@/lib/base-path";
import type { components, paths } from "@/lib/api-types.gen";
import { Button } from "@/components/ui/button";
import { ContactMediaPanel } from "./contact-media-panel";

type Contact = components["schemas"]["SupertagAppRecord"];
type ContactDetail = components["schemas"]["ContactAppDetail"];

const CONTACTS_PATH = "/api/docs/supertag-apps/contact/records" satisfies keyof paths;
const CONTACT_DETAIL_PATH = "/api/docs/supertag-apps/contact/records/{node_id}" satisfies keyof paths;

export function SupertagContacts({ onOpenNode }: { onOpenNode: (id: string) => void }) {
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<ContactDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    fetch(withBasePath(`/api/python-proxy${CONTACT_DETAIL_PATH.replace("{node_id}", encodeURIComponent(selected))}`), { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error(`連絡先の詳細を読み込めませんでした (${response.status})`);
        return response.json() as Promise<ContactDetail>;
      })
      .then(setDetail)
      .catch((error: unknown) => { if (!controller.signal.aborted) setDetailError(error instanceof Error ? error.message : "連絡先の詳細を読み込めませんでした"); });
    return () => controller.abort();
  }, [selected]);
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Contact[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const controller = new AbortController();
    const queryString = new URLSearchParams({ q: query });
    fetch(withBasePath(`/api/python-proxy${CONTACTS_PATH}?${queryString}`), { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error(`連絡先を読み込めませんでした (${response.status})`);
        return response.json() as Promise<components["schemas"]["SupertagAppRecordList"]>;
      })
      .then((data) => setItems(data.items))
      .catch((error: unknown) => { if (!controller.signal.aborted) setError(error instanceof Error ? error.message : "連絡先を読み込めませんでした"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [query]);
  if (selected) return <div className="space-y-4">
    <Button type="button" size="sm" variant="ghost" onClick={() => { setSelected(null); setDetail(null); setDetailError(""); }}>連絡先一覧へ</Button>
    {detailError ? <p role="alert" className="text-sm text-destructive">{detailError}</p> : !detail ? <p role="status" className="text-sm text-muted-foreground">読み込み中</p> : <>
      <div className="flex items-center justify-between gap-2"><h2 className="text-lg font-semibold">{detail.contact.title || "無題"}</h2><Button type="button" size="sm" variant="outline" onClick={() => onOpenNode(selected)}>Docsで開く</Button></div>
      {detail.contact.description ? <p className="text-sm">{detail.contact.description}</p> : null}
      {([ ["アカウント", detail.accounts], ["活動", detail.interactions] ] as const).map(([label, records]) => <section key={label}><h3 className="mb-2 text-sm font-medium">{label}</h3>{records.length ? <div className="grid gap-1">{records.map((record) => <button type="button" key={record.id} className="rounded border p-2 text-left text-sm hover:bg-accent" onClick={() => onOpenNode(record.id)}>{record.title || "無題"}</button>)}</div> : <p className="text-xs text-muted-foreground">ありません</p>}</section>)}
      <ContactMediaPanel nodeId={selected} canEdit={false} />
    </>}
  </div>;
  return <div className="space-y-3">
    <Input aria-label="連絡先を検索" placeholder="連絡先を検索" value={query} onChange={(event) => { setLoading(true); setError(""); setQuery(event.target.value); }} />
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    {loading ? <p role="status" className="text-sm text-muted-foreground">読み込み中</p> : !error && items.length === 0 ? <p role="status" className="text-sm text-muted-foreground">連絡先がありません</p> : null}
    <div className="grid gap-2 sm:grid-cols-2">{items.map((item) => <button type="button" key={item.id} onClick={() => { setDetail(null); setDetailError(""); setSelected(item.id); }} className="rounded-md border bg-card p-3 text-left hover:bg-accent"><span className="block text-sm font-medium">{item.title || "無題"}</span>{item.description ? <span className="block text-xs text-muted-foreground">{item.description}</span> : null}</button>)}</div>
  </div>;
}
