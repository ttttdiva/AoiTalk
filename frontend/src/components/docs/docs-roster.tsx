"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { AppSelect } from "@/components/ui/app-select";
import type { components } from "@/lib/api-types.gen";
import { withBasePath } from "@/lib/base-path";

type Row = Record<string, unknown>;
type Detail = { account: Row; identity: Row; notes: Row[]; evidence: Row[]; relations: Row[] };
type Pending = { instance: string; args: Record<string, unknown> };
const endpoint = "/api/python-proxy/api/docs/event-monitor-roster";


class RosterError extends Error {
  constructor(public code: string, message: string) { super(message); }
}
async function request<T>(action: string, args: Row, libraryId: string | null, instance?: string): Promise<T> {
  const body: components["schemas"]["RosterRequest"] = {
    action,
    args,
    ...(libraryId ? { docs_library_id: libraryId } : {}),
    ...(instance ? { instance_id: instance } : {}),
  };
  let response: Response;
  try {
    response = await fetch(withBasePath(endpoint), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch { throw new RosterError("unknown_outcome", "通信結果を確認できません。"); }
  let result: { data?: T; detail?: { code?: string; message?: string } };
  try { result = await response.json(); } catch { throw new RosterError("unknown_outcome", "応答を確認できません。"); }
  if (!response.ok) throw new RosterError(result.detail?.code ?? "unknown_outcome", result.detail?.message ?? "名簿を利用できません。");
  return result.data as T;
}
const text = (value: unknown) => value == null ? "" : String(value);
const labels: Record<string, string> = { platform: "サービス", handle: "アカウント", public_name: "公開名", visibility: "公開状態", kind: "種類", state: "状態", text: "メモ", author: "記録者", quote: "引用", source_date: "出典日", observed_at: "記録日時", csv_name: "CSV名", observed_name: "確認したCSV名", desired_name: "名簿名", sync_state: "同期状態" };
function Rows({ rows, onOpen }: { rows: Row[]; onOpen?: (id: string) => void }) {
  if (!rows.length) return <p className="text-sm text-muted-foreground">なし</p>;
  return <ul className="space-y-2">{rows.map((row, index) => {
    const accountId = text(row.account_id || row.source_id);
    const url = text(row.url);
    let safeUrl = "";
    try { const parsed = new URL(url); if (parsed.protocol === "http:" || parsed.protocol === "https:") safeUrl = parsed.href; } catch { /* No usable link. */ }
    return <li key={text(row.id) || index} className="rounded border p-2 text-sm break-words">{Object.entries(labels).filter(([key]) => row[key] != null && row[key] !== "").map(([key, label]) => <div key={key}><span className="text-muted-foreground">{label}: </span>{text(row[key])}</div>)}{safeUrl && <a className="text-primary underline" href={safeUrl} target="_blank" rel="noopener noreferrer">出典を開く</a>}{onOpen && accountId && <Button variant="outline" onClick={() => onOpen(accountId)}>対象アカウントを開く</Button>}</li>;
  })}</ul>;
}

export function DocsRoster({ libraryId, userId, onOpenNode, referenceNodeId }: { libraryId: string | null; userId: string | null; onOpenNode: (id: string) => void; referenceNodeId?: string }) {
  const pendingKey = userId ? `docs-event-monitor-roster-pending:${userId}:${libraryId ?? "personal"}` : "";
  const [instance, setInstance] = useState("");
  const lastInstanceRef = useRef("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [accounts, setAccounts] = useState<Row[]>([]);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [unresolved, setUnresolved] = useState<Record<string, Row[]> | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const [storageReady, setStorageReady] = useState(false);
  const [checked, setChecked] = useState(false);
  const [noteId, setNoteId] = useState("");
  const [note, setNote] = useState("");
  const [url, setUrl] = useState("");
  const [quote, setQuote] = useState("");
  const [sourceDate, setSourceDate] = useState("");
  const [state, setState] = useState("user_confirmed");
  useEffect(() => { void Promise.resolve().then(() => { try { if (!pendingKey) throw new Error("missing user"); const saved = sessionStorage.getItem(pendingKey); if (saved) setPending(JSON.parse(saved) as Pending); setStorageReady(true); } catch { setError("未確定の操作を読み取れません。新しい更新は行えません。"); } }); }, [pendingKey]);
  const remember = (value: Pending | null) => { try { if (!pendingKey) throw new Error("missing user"); if (value) sessionStorage.setItem(pendingKey, JSON.stringify(value)); else sessionStorage.removeItem(pendingKey); setPending(value); } catch { setStorageReady(false); throw new Error("操作状態を保存できません。更新を中止しました。"); } };
  const resetDraft = () => { setNoteId(""); setNote(""); setUrl(""); setQuote(""); setSourceDate(""); setState("user_confirmed"); };
  const connect = useCallback(async () => { try { const data = await request<{ instance_id: string }>("status", {}, libraryId); if (lastInstanceRef.current && lastInstanceRef.current !== data.instance_id) { setAccounts([]); setDetail(null); setUnresolved(null); setNoteId(""); setNote(""); setUrl(""); setQuote(""); setSourceDate(""); setState("user_confirmed"); } lastInstanceRef.current = data.instance_id; setInstance(data.instance_id); setError(""); } catch (e) { setInstance(""); setError(e instanceof Error ? e.message : "EventMonitor に接続できません。"); } }, [libraryId]);
  useEffect(() => { void Promise.resolve().then(connect); }, [connect]);
  const run = async (fn: () => Promise<void>) => { if (busyRef.current) return; busyRef.current = true; setBusy(true); setError(""); try { await fn(); } catch (e) { if (e instanceof RosterError && (e.code === "instance_mismatch" || e.code === "unavailable" || e.code === "disabled")) setInstance(""); setError(e instanceof Error ? e.message : "処理に失敗しました。"); } finally { busyRef.current = false; setBusy(false); } };
  const search = async (next: number) => { const rows = await request<Row[]>("search", { query, limit: 50, offset: next }, libraryId, instance); setAccounts(rows); setOffset(next); setDetail(null); setUnresolved(null); resetDraft(); };
  const open = async (id: string) => { const result = await request<Detail>("get_account", { account_id: id }, libraryId, instance); if (text(detail?.account.id) !== id) resetDraft(); setDetail(result); setUnresolved(null); };
  useEffect(() => {
    if (!instance || !referenceNodeId) return;
    let live = true;
    void request<{ account_id: string }>("get_reference", { node_id: referenceNodeId }, libraryId, instance)
      .then((ref) => request<Detail>("get_account", { account_id: ref.account_id }, libraryId, instance))
      .then((value) => { if (live) { resetDraft(); setDetail(value); } })
      .catch((e: unknown) => { if (live) setError(e instanceof Error ? e.message : "参照を開けません。"); });
    return () => { live = false; };
  }, [instance, libraryId, referenceNodeId]);
  const finish = async (operation: Pending) => { remember(null); resetDraft(); await open(text(operation.args.account_id)); };
  const send = async (operation: Pending, retry = false) => {
    try { await request("upsert_note", operation.args, libraryId, operation.instance); }
    catch (e) {
      if (e instanceof RosterError && e.code === "conflict") { remember(null); await open(text(operation.args.account_id)); throw new Error("他の更新と競合しました。再取得した内容を確認してから保存してください。"); }
      if (!retry && e instanceof RosterError && ["invalid_request", "not_found", "disabled", "forbidden", "unauthenticated", "unavailable", "instance_mismatch", "guard_unsupported"].includes(e.code)) remember(null);
      throw e;
    }
    await finish(operation);
  };
  return <div className="min-w-0 flex-1 overflow-auto p-6 space-y-4" data-docs-roster>
    <h1 className="text-xl font-semibold">活動アカウント名簿</h1>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <Button variant="outline" disabled={busy} onClick={() => void run(connect)}>接続を再確認</Button>
    {pending && <div role="alert" className="space-y-2 rounded border border-amber-500 p-3 text-sm"><p>メモの保存結果が未確定です。新しい更新はできません。</p><div className="flex gap-2"><Button disabled={busy} variant="outline" onClick={() => void run(async () => { const result = await request<{ state: string }>("operation_status", { operation_id: pending.args.operation_id }, libraryId, pending.instance); if (result.state === "committed") await finish(pending); else { setChecked(true); setError("まだ確定を確認できません。同じ内容で再送できます。"); } })}>操作状態を確認</Button><Button disabled={busy || !checked} variant="outline" onClick={() => void run(() => send(pending, true))}>同じ内容で再送</Button></div></div>}
    <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); void run(() => search(0)); }}><input className="min-w-48 rounded border bg-background px-2" aria-label="名簿検索" value={query} onChange={(e) => setQuery(e.target.value)} /><Button type="submit" disabled={!instance || busy}>検索</Button><Button type="button" variant="outline" disabled={!instance || busy} onClick={() => void run(async () => { setUnresolved(await request<Record<string, Row[]>>("unresolved", { limit: 100, offset: 0 }, libraryId, instance)); setDetail(null); resetDraft(); })}>未解決</Button></form>
    {unresolved ? <div className="space-y-4">{[["relations", "未解決の関係"], ["manual_notes", "未解決のメモ"], ["csv_conflicts", "CSV名の競合"]].map(([key, label]) => <section key={key}><h2 className="font-medium">{label}</h2><Rows rows={unresolved[key] ?? []} onOpen={(id) => void run(() => open(id))} /></section>)}</div> : <div className="flex flex-wrap gap-4"><div className="w-72 space-y-1">{accounts.map((account) => <button type="button" key={text(account.id)} className="block w-full rounded border p-2 text-left text-sm hover:bg-accent" onClick={() => void run(() => open(text(account.id)))}>{text(account.display_name)} / {text(account.platform)} @{text(account.handle)}</button>)}<div className="flex gap-2"><Button variant="outline" disabled={busy || offset === 0} onClick={() => void run(() => search(Math.max(0, offset - 50)))}>前へ</Button><Button variant="outline" disabled={busy || accounts.length < 50} onClick={() => void run(() => search(offset + 50))}>次へ</Button></div></div>
    {detail && <div className="min-w-0 flex-1 space-y-4"><h2 className="text-lg font-medium">{text(detail.identity.display_name)} / @{text(detail.account.handle)}</h2><Button variant="outline" disabled={busy} onClick={() => void run(async () => { const ref = await request<{ node_id: string }>("ensure_reference", { account_id: detail.account.id }, libraryId, instance); onOpenNode(ref.node_id); })}>Docs参照を開く</Button><section><h3 className="font-medium">アカウント</h3><Rows rows={[detail.account]} /></section><section><h3 className="font-medium">関連</h3><Rows rows={detail.relations} /></section><section><h3 className="font-medium">根拠</h3><Rows rows={detail.evidence} /></section><section><h3 className="font-medium">メモ</h3><Rows rows={detail.notes} />{detail.notes.filter((n) => n.author === "user").map((n) => <Button key={text(n.id)} variant="outline" disabled={!!pending} onClick={() => { setNoteId(text(n.id)); setNote(text(n.text)); setState(text(n.state)); const evidence = detail.evidence.find((e) => e.id === n.evidence_id); setUrl(text(evidence?.url)); setQuote(text(evidence?.quote)); setSourceDate(text(evidence?.source_date)); }}>メモを訂正: {text(n.text).slice(0, 30)}</Button>)}</section>
    <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); void run(async () => { const operation = { instance, args: { operation_id: crypto.randomUUID(), account_id: detail.account.id, expected_revision: detail.account.revision, text: note, ...(noteId ? { note_id: noteId } : {}), ...(url ? { url } : {}), ...(quote ? { quote } : {}), ...(sourceDate ? { source_date: sourceDate } : {}), state } }; setChecked(false); remember(operation); await send(operation); }); }}><h3 className="font-medium">{noteId ? "メモを訂正" : "メモを追加"}</h3><textarea required maxLength={16000} aria-label="メモ" className="w-full rounded border bg-background p-2" value={note} onChange={(e) => setNote(e.target.value)} /><input aria-label="根拠URL" placeholder="根拠URL（任意）" className="w-full rounded border bg-background p-2" value={url} onChange={(e) => setUrl(e.target.value)} /><textarea aria-label="引用" placeholder="引用（任意）" className="w-full rounded border bg-background p-2" value={quote} onChange={(e) => setQuote(e.target.value)} /><input type="text" placeholder="出典日（任意）" aria-label="出典日" className="rounded border bg-background p-2" value={sourceDate} onChange={(e) => setSourceDate(e.target.value)} /><AppSelect aria-label="状態" className="rounded border bg-background p-2" value={state} onChange={(e) => setState(e.target.value)}><option value="user_confirmed">確認済み</option><option value="unresolved">未解決</option><option value="rejected">却下</option></AppSelect><p className="text-sm">保存すると、このメモと根拠をEventMonitorに送信します。</p><Button type="submit" disabled={!instance || !storageReady || !!pending || busy}>保存</Button>{noteId && <Button type="button" variant="outline" onClick={() => { setNoteId(""); setNote(""); setUrl(""); setQuote(""); setSourceDate(""); setState("user_confirmed"); }}>訂正をやめる</Button>}</form></div>}</div>}
  </div>;
}
