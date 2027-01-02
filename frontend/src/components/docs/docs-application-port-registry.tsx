"use client";

import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowUpRight, BookOpen, CheckCircle2, Layers3, Network, RefreshCw, Search, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { cn } from "@/lib/utils";
import { fieldValueToDraft } from "./docs-utils";
import type { DocsApiFetch } from "./docs-workspace-shared";
import type { DocsField, DocsFieldValue, DocsNode, DocsNodeSupertag, DocsSupertag } from "./types";

type ChildPage = {
  nodes: DocsNode[];
  node_supertags: DocsNodeSupertag[];
  field_values: DocsFieldValue[];
  next_cursor: string | null;
};

type RegistryRow = {
  id: string;
  title: string;
  port: number | null;
  repo: string;
  purpose: string;
  protocol: string;
  status: string;
  bind: string;
  evidence: string;
  checked: string;
};

export function registryRootId(tag: Pick<DocsSupertag, "config_json">): string | null {
  const config = tag.config_json;
  return config?.registry_view === "application_ports" && typeof config.registry_root_id === "string"
    ? config.registry_root_id : null;
}

export function registryRows(pages: ChildPage[], tagId: string, rootId: string, fields: DocsField[]): RegistryRow[] {
  const fieldIds = new Map(fields.map((field) => [field.name, field.id]));
  const tagged = new Set(pages.flatMap((p) => p.node_supertags).filter((x) => x.supertag_id === tagId).map((x) => x.node_id));
  const values = new Map(pages.flatMap((p) => p.field_values).map((v) => [v.node_id + ":" + v.field_id, v]));
  const nodes = new Map(pages.flatMap((p) => p.nodes).map((n) => [n.id, n]));
  const get = (id: string, name: string) => fieldValueToDraft(values.get(id + ":" + fieldIds.get("台帳" + name))).trim();
  return Array.from(nodes.values())
    .filter((n) => tagged.has(n.id) && n.parent_id === rootId && !n.archived_at)
    .map((n) => {
      const raw = get(n.id, "ポート番号");
      const port = Number(raw);
      return {
        id: n.id, title: n.title,
        port: raw && Number.isInteger(port) && port >= 1 && port <= 65535 ? port : null,
        repo: get(n.id, "リポジトリ"),
        purpose: get(n.id, "用途"),
        protocol: get(n.id, "プロトコル").toUpperCase(),
        status: get(n.id, "状態"),
        bind: get(n.id, "バインド"),
        evidence: get(n.id, "根拠"),
        checked: get(n.id, "確認日"),
      };
    });
}

export function registryKey(row: RegistryRow): string | null {
  return row.status !== "解放済" && row.port !== null && ["TCP", "UDP"].includes(row.protocol)
    ? row.protocol + ":" + row.port : null;
}

export function isUnresolved(row: RegistryRow): boolean {
  return row.status !== "解放済" && (row.port === null || !row.repo || !row.purpose || !["TCP", "UDP"].includes(row.protocol) || !["予約済", "稼働確認"].includes(row.status));
}

export function registryConflicts(rows: RegistryRow[]): Set<string> {
  const counts = new Map<string, number>();
  for (const row of rows) {
    const key = registryKey(row);
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return new Set(Array.from(counts).filter(([, count]) => count > 1).map(([key]) => key));
}

export function ApplicationPortRegistry({ apiFetch, rootId, tag, fields, onOpenNode, onShowOutline, outlineLabel = "Docs本文" }: {
  apiFetch: DocsApiFetch;
  rootId: string;
  tag: DocsSupertag;
  fields: DocsField[];
  onOpenNode: (id: string) => void;
  onShowOutline: () => void;
  outlineLabel?: string;
}) {
  const [refresh, setRefresh] = useState(0);
  const [result, setResult] = useState<{ root: string; revision: number; pages: ChildPage[] | null; error: string } | null>(null);
  const current = result?.root === rootId && result.revision === refresh ? result : null;
  const pages = current?.pages ?? null;
  const error = current?.error ?? "";
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [protocol, setProtocol] = useState("all");
  const [sort, setSort] = useState("port");
  useEffect(() => {
    const controller = new AbortController();
    async function read() {
      const result: ChildPage[] = [];
      const cursors = new Set<string>();
      let cursor: string | null = null;
      do {
        const params = new URLSearchParams({ limit: "200" });
        if (cursor) params.set("cursor", cursor);
        const page: ChildPage = await apiFetch("/api/docs/nodes/" + encodeURIComponent(rootId) + "/children?" + params, { signal: controller.signal, cache: "no-store" });
        if (!Array.isArray(page.nodes) || !Array.isArray(page.node_supertags) || !Array.isArray(page.field_values)) throw new Error("台帳の応答が不正です");
        result.push(page);
        cursor = page.next_cursor;
        if (cursor && cursors.has(cursor)) throw new Error("ページングの応答が不正です");
        if (cursor) cursors.add(cursor);
      } while (cursor && !controller.signal.aborted);
      if (!controller.signal.aborted) setResult({ root: rootId, revision: refresh, pages: result, error: "" });
    }
    void read().catch((e: unknown) => {
      if (!controller.signal.aborted) setResult({ root: rootId, revision: refresh, pages: null, error: e instanceof Error ? e.message : "台帳を取得できませんでした" });
    });
    return () => controller.abort();
  }, [apiFetch, rootId, refresh]);
  const schemaReady = ["ポート番号", "リポジトリ", "用途", "プロトコル", "状態", "バインド", "根拠", "確認日"].every((name) => fields.some((f) => f.name === "台帳" + name));
  const rows = useMemo(() => pages ? registryRows(pages, tag.id, rootId, fields) : [], [pages, tag.id, rootId, fields]);
  const conflicts = useMemo(() => registryConflicts(rows), [rows]);
  const hasConflict = (r: RegistryRow) => conflicts.has(registryKey(r) ?? "");
  const unresolved = rows.filter(isUnresolved);
  const used = new Set(rows.map(registryKey).filter(Boolean)).size;
  const repos = new Set(rows.map((r) => r.repo).filter(Boolean)).size;
  const q = query.trim().toLowerCase();
  const filtered = rows.filter((r) =>
    (status === "all" || (status === "conflict" ? hasConflict(r) : status === "unresolved" ? isUnresolved(r) : r.status === status)) &&
    (protocol === "all" || r.protocol === protocol) &&
    (!q || [r.port, r.repo, r.purpose, r.protocol, r.status, r.bind, r.evidence, r.title].join(" ").toLowerCase().includes(q))
  ).sort((a, b) => sort === "repo" ? a.repo.localeCompare(b.repo) || (a.port ?? Infinity) - (b.port ?? Infinity) : (a.port ?? Infinity) - (b.port ?? Infinity) || a.repo.localeCompare(b.repo));
  const policy = pages?.flatMap((p) => p.nodes).find((n) => n.parent_id === rootId && n.title === "運用ルール・新規ポートの予約方法");
  const metrics = [
    { label: "登録レコード", value: rows.length, desc: repos + " リポジトリ・基盤", Icon: Layers3 },
    { label: "確保・保留中の番号", value: used, desc: "TCP / UDP 別に集計", Icon: ShieldCheck },
    { label: "重複ポート", value: conflicts.size, desc: "同一プロトコルの設定競合候補", Icon: AlertTriangle },
    { label: "要確認レコード", value: unresolved.length, desc: "確認完了まで新規利用不可", Icon: Network },
  ];
  return (
    <section className="min-w-0 flex-1 overflow-auto bg-muted/15" data-docs-history-main-scroll="main" data-application-port-registry>
      <div className="mx-auto w-full max-w-7xl space-y-5 px-4 py-6 sm:px-6 lg:px-8">
        <header className="rounded-2xl border bg-card px-5 py-5 sm:px-7 sm:py-6 shadow-sm">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="mb-2 flex items-center gap-2 text-xs font-semibold tracking-widest text-teal-600 dark:text-teal-400"><Network className="size-4" /> DEVELOPMENT / PORT REGISTRY</p>
              <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">{tag.name}</h1>
              <p className="mt-2 text-sm text-muted-foreground">ローカル開発端末のサービス・ポート割当を一元管理。停止中の予約も維持します。</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" onClick={() => setRefresh((v) => v + 1)}><RefreshCw className="size-4" /> 再読込</Button>
              <Button variant="outline" size="sm" onClick={onShowOutline}><BookOpen className="size-4" /> {outlineLabel}</Button>
              {policy && <Button size="sm" onClick={() => onOpenNode(policy.id)}>運用ルール <ArrowUpRight className="size-4" /></Button>}
            </div>
          </div>
        </header>
        {error ? <div role="alert" className="rounded-xl border border-destructive/40 bg-card p-5 text-sm text-destructive">取得失敗: {error}。未取得の状態では空きポートを判断しないでください。</div> : !pages || !schemaReady ? <div role="status" className="rounded-xl border bg-card p-8 text-center text-sm text-muted-foreground">すべての台帳レコードとフィールド定義を読み込み中…</div> : <>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {metrics.map(({ label, value, desc, Icon }, i) => (
              <button type="button" key={label} onClick={() => setStatus(i === 2 ? "conflict" : i === 3 ? "unresolved" : "all")} className="rounded-xl border bg-card p-4 text-left shadow-sm transition-colors hover:bg-accent/40">
                <div className="flex items-center justify-between gap-2 text-sm text-muted-foreground"><span>{label}</span><Icon className={cn("size-4", i === 2 && value > 0 ? "text-amber-500" : "text-teal-600 dark:text-teal-400")} /></div>
                <div className="mt-2 text-3xl font-semibold tabular-nums tracking-tight">{value}</div>
                <div className="mt-1 text-xs text-muted-foreground">{desc}</div>
              </button>
            ))}
          </div>
          <div className="flex gap-3 rounded-xl border border-teal-500/25 bg-teal-500/5 p-4 text-sm">
            <ShieldCheck className="mt-0.5 size-5 shrink-0 text-teal-600 dark:text-teal-400" />
            <div><p className="font-medium">新規開発の候補帯：20000–29999</p><p className="mt-1 text-muted-foreground">未登録＝空き確定ではありません。OSの実使用・除外範囲・実設定を確認し、使用前にDocsで予約してください。</p></div>
          </div>
          <div className="overflow-hidden rounded-xl border bg-card shadow-sm">
            <div className="space-y-3 border-b p-4">
              <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="font-semibold">ポート一覧</h2><span className="text-xs tabular-nums text-muted-foreground">{filtered.length} / {rows.length} 件</span></div>
              <div className="flex flex-wrap gap-2">
                <div className="relative min-w-48 flex-1"><Search className="absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" /><Input className="pl-9" placeholder="ポート番号、アプリ名、用途で検索" aria-label="台帳を検索" value={query} onChange={(e) => setQuery(e.target.value)} /></div>
                <AppSelect title="状態で絞り込み" aria-label="状態で絞り込み" value={status} onChange={(e) => setStatus(e.target.value)} className="h-9 rounded-md border bg-background px-3 text-sm"><option value="all">すべての状態</option><option value="conflict">重複ポート</option><option value="unresolved">要確認・競合候補</option>{["稼働確認", "予約済", "設定競合候補", "要確認", "解放済"].map((s) => <option key={s}>{s}</option>)}</AppSelect>
                <AppSelect title="プロトコル" aria-label="プロトコル" value={protocol} onChange={(e) => setProtocol(e.target.value)} className="h-9 rounded-md border bg-background px-3 text-sm"><option value="all">TCP / UDP</option><option>TCP</option><option>UDP</option></AppSelect>
                <AppSelect title="並び順" aria-label="並び順" value={sort} onChange={(e) => setSort(e.target.value)} className="h-9 rounded-md border bg-background px-3 text-sm"><option value="port">ポート順</option><option value="repo">アプリ順</option></AppSelect>
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[780px] text-left text-sm">
                <thead className="bg-muted/40 text-xs text-muted-foreground"><tr>{["ポート / プロトコル", "アプリケーション / 用途", "状態", "バインド", "確認・根拠", ""].map((h, i) => <th key={i} className="px-4 py-3 font-medium">{h}</th>)}</tr></thead>
                <tbody className="divide-y">
                  {filtered.map((r) => <tr key={r.id} className={cn("hover:bg-muted/30", hasConflict(r) && "bg-amber-500/5")}>
                    <td className="whitespace-nowrap px-4 py-3"><div className="font-mono text-lg font-semibold tabular-nums">{r.port ?? "—"}</div><div className="text-xs text-muted-foreground">{r.protocol || "未設定"}</div></td>
                    <td className="px-4 py-3"><button type="button" onClick={() => onOpenNode(r.id)} className="font-medium hover:underline">{r.repo || r.title}</button><div className="mt-0.5 text-xs text-muted-foreground">{r.purpose || "用途未設定"}</div></td>
                    <td className="px-4 py-3"><div className="flex flex-wrap gap-1"><span className={cn("whitespace-nowrap rounded-full border px-2 py-1 text-xs font-medium", r.status === "稼働確認" ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : r.status === "予約済" ? "border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300" : "border-border bg-muted text-muted-foreground")}>{r.status || "未設定"}</span>{hasConflict(r) && <span className="whitespace-nowrap rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-xs text-amber-700 dark:text-amber-300">重複候補</span>}</div></td>
                    <td className="px-4 py-3 font-mono text-xs text-muted-foreground">{r.bind || "未確認"}</td>
                    <td className="max-w-64 px-4 py-3 text-xs text-muted-foreground"><div>{r.checked || "未確認"}</div><div className="mt-1 break-words">{r.evidence}</div></td>
                    <td className="px-3 py-3"><Button size="icon" variant="ghost" aria-label={r.title + " を開く"} onClick={() => onOpenNode(r.id)}><ArrowUpRight className="size-4" /></Button></td>
                  </tr>)}
                  {!filtered.length && <tr><td colSpan={6} className="px-4 py-10 text-center text-muted-foreground">該当する登録はありません。実際の空き状況は別途確認してください。</td></tr>}
                </tbody>
              </table>
            </div>
            <footer className="flex items-center gap-2 border-t px-4 py-3 text-xs text-muted-foreground"><CheckCircle2 className="size-3.5" /> Docs正本から全ページ取得済み · 番号の重複は保守的に判定（バインドの違いを含む）</footer>
          </div>
        </>}
      </div>
    </section>
  );
}
