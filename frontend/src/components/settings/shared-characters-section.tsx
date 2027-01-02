"use client";

import { Button } from "@/components/ui/button";
import { AppSelect } from "@/components/ui/app-select";
import { useEffect, useRef, useState } from "react";
import { sharedCharacterApi as api, type SharedListItem, type SharedProfile, type SharedRevision } from "@/lib/shared-character-api";
import { Users } from "lucide-react";
import { SettingsDisclosure } from "./settings-disclosure";

const fields = [
  ["management_name", "管理名", 100], ["name", "会話・物語中の名前", 100],
  ["description", "説明", 4000], ["personality_summary", "性格", 1000],
  ["tone", "口調", 1000], ["example_messages", "会話例", 4000], ["appearance", "外見", 2000],
] as const;
const blank = (): SharedProfile => ({ shared_id: crypto.randomUUID(), kind: "general", base_shared_id: null, management_name: "", name: "", aliases: [], description: "", personality_summary: "", tone: "", example_messages: "", appearance: "", representative_asset: null, owner: "41" });
const labels: Record<string, string> = { management_name: "管理名", name: "名前", kind: "種別", base_shared_id: "一般版", aliases: "別名", description: "説明", personality_summary: "性格", tone: "口調", example_messages: "会話例", appearance: "外見" };
const valueText = (v: unknown) => Array.isArray(v) ? v.join("、") : v == null ? "なし" : String(v);
export function ProfileDifferences({ left, right, items = [] }: { left: SharedProfile; right: SharedProfile; items?: SharedListItem[] }) {
  const keys = ["management_name", "name", "kind", "base_shared_id", "aliases", "description", "personality_summary", "tone", "example_messages", "appearance"] as const;
  const differences = keys.filter(k => JSON.stringify(left[k]) !== JSON.stringify(right[k]));
  return <div>{differences.length === 0 ? <p>差分なし</p> : differences.map(k => <div key={k} className="border-t py-1"><strong>{labels[k]}</strong><div>旧: {valueText(k === "base_shared_id" ? items.find(i => i.shared_id === left[k])?.management_name ?? left[k] : left[k])}</div><div>新: {valueText(k === "base_shared_id" ? items.find(i => i.shared_id === right[k])?.management_name ?? right[k] : right[k])}</div></div>)}</div>;
}

export function SharedCharactersSection() {
  useEffect(() => () => api.resetContext(), []);
  const editor = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<SharedListItem[]>([]);
  const [profile, setProfile] = useState<SharedProfile | null>(null);
  const [history, setHistory] = useState<SharedRevision[]>([]);
  const [left, setLeft] = useState(0); const [right, setRight] = useState(0);
  const [aliases, setAliases] = useState(""); const [error, setError] = useState("");
  const [withdrawn, setWithdrawn] = useState(false); const [query, setQuery] = useState(""); const [filter, setFilter] = useState("all"); const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false); const [loadingList, setLoadingList] = useState(false); const operation = useRef<{ payload: string; key: string } | null>(null);
  async function reload() { setLoadingList(true); try { setError(""); setItems((await api.list()).data.shared_characters); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setLoadingList(false); } }
  async function select(id: string, scroll = false) {
    try { setError(""); setSuccess(""); setBusy(true); const item = items.find(i => i.shared_id === id); const state = await api.checkUpdate(id, item?.revision ?? 0); setWithdrawn(state.data.withdrawn); const headId = state.data.withdrawn ? item?.head_revision_id : (await api.head(id)).data.head_revision_id; const revisions: SharedRevision[] = []; let next: string | null = headId ?? null;
      while (next) { const revision: SharedRevision = (await api.revision(next)).data.revision; revisions.push(revision); next = revision.previous_revision_id; }
      setHistory(revisions); setProfile(revisions[0].profile); setAliases(revisions[0].profile.aliases.join("\n")); setLeft(Math.min(1, revisions.length - 1)); setRight(0); operation.current = null; if (scroll) requestAnimationFrame(() => editor.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  async function save() {
    if (!profile || busy) return; setBusy(true); setError(""); setSuccess(""); const payload = { ...profile, aliases: aliases.split("\n").map(s => s.trim()).filter(Boolean) };
    const signature = JSON.stringify([payload, history[0]?.revision ?? 0]);
    if (operation.current?.payload !== signature) operation.current = { payload: signature, key: crypto.randomUUID() };
    try { await api.register(payload, history[0]?.revision ?? 0, operation.current.key); operation.current = null; await reload(); await select(profile.shared_id); setSuccess("保存しました"); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  return <SettingsDisclosure title="共有キャラクター" icon={<Users className="size-4" />} id="shared-characters" targetId="shared-characters" help="会話キャラやエージェントとは別に、アプリ間で共有する設定と版を管理します。" open={open} onOpenChange={(next) => { setOpen(next); if (next) void reload(); }}>
    <div className="space-y-3"><div className="flex gap-2"><Button type="button" variant="secondary" onClick={() => void reload()}>再読込</Button><Button type="button" onClick={() => { setSuccess(""); setError(""); setWithdrawn(false); setProfile(blank()); setHistory([]); setAliases(""); operation.current = null; }}>新規作成</Button></div>
      {!profile && success && <p role="status">{success}</p>}{(busy || loadingList) && <p>読み込み中...</p>}{!profile && error && <p role="alert" className="text-destructive">{error}</p>}
      <label className="flex items-center gap-2">検索 <input className="rounded border border-input bg-background px-2 py-1" aria-label="名前・別名を検索" value={query} onChange={e => setQuery(e.target.value)} /></label><label className="flex items-center gap-2">種別 <AppSelect value={filter} onChange={e => setFilter(e.target.value)}><option value="all">すべて</option><option value="general">一般版</option><option value="u1">独自版_U1</option></AppSelect></label><ul>{items.filter(item => (filter === "all" || item.kind === filter) && (item.management_name.includes(query) || item.name.includes(query) || (item.aliases ?? []).some(alias => alias.includes(query)))).map(item => <li key={item.shared_id} className="border-t py-1"><Button type="button" variant="ghost" onClick={() => void select(item.shared_id, true)}>{item.management_name}</Button> — {item.kind === "general" ? "一般版" : "独自版 _U1"} / 版 {item.revision}{item.withdrawn && "（撤回済み）"}{item.base_shared_id && <> / 一般版: <Button type="button" variant="ghost" onClick={() => void select(item.base_shared_id!, true)}>{items.find(i => i.shared_id === item.base_shared_id)?.management_name ?? item.base_shared_id}</Button></>}</li>)}</ul>
      {profile && <div ref={editor} className="space-y-2 border-t pt-2">{error && <div role="alert" className="text-destructive">{error} <Button type="button" variant="secondary" onClick={() => { if (window.confirm("編集中の内容が失われます。再読込しますか？")) void select(profile.shared_id); }}>再読込</Button></div>}{success && <p role="status">{success}</p>}{withdrawn && <p role="status">撤回済み（読み取り専用）</p>}<fieldset disabled={withdrawn}><h3 className="font-semibold">{history.length ? withdrawn ? `閲覧（撤回済み・版 ${history[0].revision}）` : `編集（版 ${history[0].revision}）` : "新規作成"}</h3>
        {fields.map(([key,label,max]) => <label key={key} className="block">{label}（{max}文字以内）<textarea className="block w-full rounded border p-1" aria-label={label} maxLength={max} value={profile[key]} onChange={e => setProfile({ ...profile, [key]: e.target.value })} /></label>)}
        <label className="block">別名（1行1件、各100文字・20件以内）<textarea className="block w-full rounded border p-1" aria-label="別名" value={aliases} onChange={e => setAliases(e.target.value)} /></label>
        <label className="flex items-center gap-2">種別 <AppSelect value={profile.kind} onChange={e => setProfile({ ...profile, kind: e.target.value as "general" | "u1", base_shared_id: null })}><option value="general">一般版</option><option value="u1">独自版 _U1</option></AppSelect></label>
        {profile.kind === "u1" && <label className="block">一般版 <AppSelect value={profile.base_shared_id ?? ""} onChange={e => setProfile({ ...profile, base_shared_id: e.target.value || null })}><option value="">なし</option>{items.filter(i => i.kind === "general").map(i => <option key={i.shared_id} value={i.shared_id}>{i.management_name}</option>)}</AppSelect></label>}
        <div className="flex gap-3"><Button type="button" disabled={busy || (profile.kind === "u1" && !profile.base_shared_id) || withdrawn} onClick={() => void save()}>新版を保存</Button>{history.length > 0 && !withdrawn && <Button type="button" variant="destructive" disabled={busy} onClick={() => { if (window.confirm("この共有キャラクターを撤回しますか？")) { setError(""); setSuccess(""); setBusy(true); void api.withdraw(profile.shared_id).then(async () => { setProfile(null); await reload(); setSuccess("撤回しました"); }).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setBusy(false)); } }}>撤回</Button>}</div>
      </fieldset>
        {history.length > 0 && <div><h4>版履歴</h4><ul>{history.map(r => <li key={r.revision_id}>版 {r.revision} — {new Date(r.created_at).toLocaleString()}</li>)}</ul><label>比較元 <AppSelect value={left} onChange={e => setLeft(Number(e.target.value))}>{history.map((r,i) => <option key={r.revision_id} value={i}>版 {r.revision}</option>)}</AppSelect></label> <label>比較先 <AppSelect value={right} onChange={e => setRight(Number(e.target.value))}>{history.map((r,i) => <option key={r.revision_id} value={i}>版 {r.revision}</option>)}</AppSelect></label><ProfileDifferences left={history[left].profile} right={history[right].profile} items={items} /></div>}
      </div>}
    </div>
  </SettingsDisclosure>;
}
