"use client";

import { SettingsToggleField } from "@/components/settings/settings-disclosure";
import { useCallback, useMemo, useState } from "react";
import useSWR from "swr";
import {
  AlertTriangle,
  ArrowRightLeft,
  History,
  Loader2,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Send,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useConfirm } from "@/hooks/use-confirm";
import {
  memoryApi,
  type MemoryScope,
  type ScopedMemory,
  type ScopedMemoryListOptions,
  type ScopedMemoryOverview,
} from "@/lib/ecc-api";

type MemoryTab = "user" | "project" | "task" | "session" | "history";

/** Long lists are shown a page at a time instead of all at once. */
const LIST_PAGE_SIZE = 10;
/** The overview previews only the first few memories of each section. */
const OVERVIEW_PREVIEW_SIZE = 3;
const OVERVIEW_STEP = 10;

const TAB_LABELS: Record<MemoryTab, string> = {
  user: "ユーザー",
  project: "プロジェクト",
  task: "タスク",
  session: "セッション",
  history: "履歴",
};

const SCOPE_LABELS: Record<MemoryScope, string> = {
  global: "全体",
  user: "ユーザー",
  project: "プロジェクト",
  task: "タスク",
  session: "セッション",
};

function dateTime(value?: string | null): string {
  return value ? new Date(value).toLocaleString("ja-JP") : "—";
}

function evidenceText(memory: ScopedMemory): string {
  const refs = memory.evidence_refs ?? [];
  if (refs.length === 0) return "根拠なし";
  return refs
    .map((ref) =>
      String(ref.label ?? ref.path ?? ref.value ?? ref.memory_id ?? ref.knowledge_node_id ?? ref.type ?? "根拠"),
    )
    .join(" / ");
}

function memoryReason(memory: ScopedMemory): string {
  const structured = memory.structured_data ?? {};
  const projection = memory.projection_metadata ?? {};
  return String(
    structured.reason ??
      structured.evidence ??
      projection.reason ??
      memory.rejection_reason ??
      memory.source_type ??
      "—",
  );
}

function runStatusVariant(status: string): "default" | "secondary" | "destructive" | "outline" {
  if (status === "failed") return "destructive";
  if (status === "completed") return "secondary";
  return "outline";
}

function backfillStatus(overview: ScopedMemoryOverview): string {
  if (overview.backfill_complete) return "完了";
  if (overview.backfill_pending === true) return "保留中";
  return "未完了";
}

function filtersFor(
  tab: MemoryTab,
  projectId?: string,
): ScopedMemoryListOptions {
  if (tab === "history") {
    return { include_history: true, ...(projectId ? { project_id: projectId } : {}) };
  }
  return {
    scope: tab,
    ...(tab === "project" && projectId ? { project_id: projectId } : {}),
  };
}

type PersonalFact = { category: string; field: string; value: string; observed_on: string };

function readPersonalFact(memory: ScopedMemory): PersonalFact | undefined {
  const fact = memory.structured_data?.personal_fact;
  if (!fact || typeof fact !== "object" || Array.isArray(fact)) return undefined;
  const data = fact as Record<string, unknown>;
  if (typeof data.category !== "string" || typeof data.field !== "string" || typeof data.value !== "string") return undefined;
  return { category: data.category, field: data.field, value: data.value,
    observed_on: typeof data.observed_on === "string" ? data.observed_on : "" };
}

function factContent(fact: PersonalFact) {
  return fact.category.trim() + " / " + fact.field.trim() + ": " + fact.value.trim();
}

function factValid(fact: PersonalFact) {
  return Boolean(fact.category.trim() && fact.field.trim() && fact.value.trim());
}

type EditorState = {
  personalFact?: PersonalFact;
  memory?: ScopedMemory;
  content: string;
  memoryType: string;
  scope: MemoryScope;
  scopeId: string;
  importance: number;
  evidence: string;
};

export function ScopedMemoryManager({
  projectId,
  projectName,
  projectOnly = false,
  readOnly = false,
}: {
  projectId?: string;
  projectName?: string;
  projectOnly?: boolean;
  readOnly?: boolean;
}) {
  const confirm = useConfirm();
  const [tab, setTab] = useState<MemoryTab>(projectOnly ? "project" : "user");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [moveMemory, setMoveMemory] = useState<ScopedMemory | null>(null);
  const [targetScope, setTargetScope] = useState<MemoryScope>("user");
  const [targetScopeId, setTargetScopeId] = useState("");
  const [query, setQuery] = useState("");
  const [listLimit, setListLimit] = useState(LIST_PAGE_SIZE);
  const [sectionLimits, setSectionLimits] = useState<Record<string, number>>({});
  const [lineage, setLineage] = useState<{
    memory: ScopedMemory;
    ancestors: ScopedMemory[];
    descendants: ScopedMemory[];
  } | null>(null);

  const filters = useMemo(() => filtersFor(tab, projectId), [projectId, tab]);
  const memoryKey = `scoped-memory:${tab}:${projectId ?? "all"}`;
  const { data: memories = [], mutate, isLoading } = useSWR(
    memoryKey,
    async () => (await memoryApi.list(filters)).memories ?? [],
    { revalidateOnFocus: false },
  );
  const { data: settings, mutate: mutateSettings } = useSWR(
    `scoped-memory-settings:${projectId ?? "user"}`,
    async () => (await memoryApi.getSettings(projectId)).settings,
    { revalidateOnFocus: false },
  );
  const { data: overview, mutate: mutateOverview } = useSWR<ScopedMemoryOverview>(
    projectOnly ? null : "scoped-memory-overview",
    async () => (await memoryApi.getOverview()).overview,
    { revalidateOnFocus: false },
  );
  const { data: jobsResponse, mutate: mutateJobs } = useSWR(
    tab === "history" ? "scoped-memory-jobs" : null,
    async () => await memoryApi.listJobs(),
    { revalidateOnFocus: false },
  );
  const jobs = jobsResponse?.jobs ?? [];
  const dreamingRuns = jobsResponse?.dreaming_runs ?? [];

  const normalizedQuery = query.trim().toLocaleLowerCase();
  const filteredMemories = useMemo(
    () =>
      normalizedQuery
        ? memories.filter((memory) =>
            [memory.content, memory.memory_type, memoryReason(memory)].some((value) =>
              String(value ?? "").toLocaleLowerCase().includes(normalizedQuery),
            ),
          )
        : memories,
    [memories, normalizedQuery],
  );
  const shownMemories = filteredMemories.slice(0, listLimit);

  const visibleTabs = projectOnly
    ? (["project", "history"] as MemoryTab[])
    : (Object.keys(TAB_LABELS) as MemoryTab[]);

  const run = useCallback(
    async (key: string, action: () => Promise<unknown>) => {
      setBusy(key);
      setError(null);
      try {
        await action();
        await Promise.all([mutate(), mutateJobs(), mutateOverview()]);
      } catch (err) {
        setError(err instanceof Error ? err.message : "メモリ操作に失敗しました");
      } finally {
        setBusy(null);
      }
    },
    [mutate, mutateJobs, mutateOverview],
  );

  const openNew = () => {
    const scope: MemoryScope = tab === "project" && projectId ? "project" : "user";
    setEditor({
      content: "",
      memoryType: "fact",
      scope,
      scopeId: scope === "project" ? projectId ?? "" : "",
      importance: 5,
      evidence: "",
    });
  };

  const openEdit = (memory: ScopedMemory) => {
    setEditor({
      memory,
      personalFact: readPersonalFact(memory),
      content: memory.content,
      memoryType: memory.memory_type,
      scope: memory.scope_type,
      scopeId: memory.scope_id ?? "",
      importance: memory.importance ?? 5,
      evidence: evidenceText(memory) === "根拠なし" ? "" : evidenceText(memory),
    });
  };

  const saveEditor = async () => {
    if (!editor || (editor.personalFact ? !factValid(editor.personalFact) : !editor.content.trim())) return;
    const fact = editor.personalFact;
    const content = fact ? factContent(fact) : editor.content.trim();
    const structured = fact ? {
      ...(editor.memory?.structured_data ?? {}),
      personal_fact: {
        category: fact.category.trim(), field: fact.field.trim(), value: fact.value.trim(),
        ...(fact.observed_on ? { observed_on: fact.observed_on } : {}),
      },
    } : undefined;
    await run(editor.memory?.id ?? "new", async () => {
      if (editor.memory) {
        await memoryApi.update(editor.memory.id, {
          version: editor.memory.version,
          content,
          memory_type: fact ? "fact" : editor.memoryType,
          ...(structured ? { structured_data: structured } : {}),
          importance: editor.importance,
        });
      } else {
        const scopeId = editor.scopeId.trim() || undefined;
        await memoryApi.create({
          content,
          memory_type: fact ? "fact" : editor.memoryType,
          ...(structured ? { structured_data: structured } : {}),
          scope: fact ? "user" : editor.scope,
          scope_id: scopeId,
          project_id: editor.scope === "project" ? projectId ?? scopeId : undefined,
          task_id: editor.scope === "task" ? scopeId : undefined,
          session_id: editor.scope === "session" ? scopeId : undefined,
          evidence_refs: editor.evidence.trim()
            ? [{ type: "manual", value: editor.evidence.trim() }]
            : [],
          importance: editor.importance,
          idempotency_key: crypto.randomUUID(),
        });
      }
      setEditor(null);
    });
  };

  const forget = async (memory: ScopedMemory) => {
    if (!(await confirm({
      description: `「${memory.content.slice(0, 40)}」を忘却しますか？履歴は監査用に残ります。`,
      destructive: true,
    }))) return;
    await run(memory.id, () => memoryApi.delete(memory.id, memory.version));
  };

  const togglePin = (memory: ScopedMemory) =>
    run(memory.id, () =>
      memoryApi.update(memory.id, {
        version: memory.version,
        is_pinned: !memory.is_pinned,
      }),
    );

  const openMove = (memory: ScopedMemory) => {
    setMoveMemory(memory);
    setTargetScope(memory.scope_type === "user" ? "project" : "user");
    setTargetScopeId(memory.scope_type === "project" ? "" : projectId ?? "");
  };

  const move = async () => {
    if (!moveMemory) return;
    const scopeId = targetScopeId.trim() || undefined;
    await run(moveMemory.id, async () => {
      await memoryApi.moveScope(moveMemory.id, {
        version: moveMemory.version,
        scope: targetScope,
        scope_id: scopeId,
        project_id: targetScope === "project" ? projectId ?? scopeId : undefined,
        task_id: targetScope === "task" ? scopeId : undefined,
        session_id: targetScope === "session" ? scopeId : undefined,
      });
      setMoveMemory(null);
    });
  };

  const explain = async (memory: ScopedMemory) => {
    await run(`explain:${memory.id}`, async () => {
      const response = await memoryApi.explain(memory.id);
      setLineage({
        memory: response.memory,
        ancestors: response.lineage.ancestors,
        descendants: response.lineage.descendants,
      });
    });
  };

  const updateUserToggle = async (enabled: boolean) => {
    setError(null);
    try {
      await memoryApi.updateSettings({ user_auto_enabled: enabled });
      await mutateSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : "設定の保存に失敗しました");
    }
  };

  const updateProjectToggle = async (enabled: boolean) => {
    if (!projectId) return;
    setError(null);
    try {
      await memoryApi.updateSettings({
        project_id: projectId,
        project_auto_enabled: enabled,
      });
      await mutateSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : "設定の保存に失敗しました");
    }
  };

  const renderMemory = (memory: ScopedMemory) => (
    <article key={memory.id} className="@container rounded-md border p-3" data-memory-item={memory.id}>
      <div className="flex flex-col gap-2 @xl:flex-row @xl:items-start @xl:gap-3">
        <div className="min-w-0 flex-1">
          <p className="line-clamp-4 whitespace-pre-wrap break-words text-sm leading-relaxed" title={memory.content}>{memory.content}</p>
          <div className="mt-2 flex flex-wrap gap-1">
            <Badge variant="outline">{SCOPE_LABELS[memory.scope_type] ?? memory.scope_type}</Badge>
            <Badge variant="outline">{readPersonalFact(memory) ? "個人情報" : memory.memory_type}</Badge>
            <Badge variant={memory.status === "active" ? "secondary" : "outline"}>{memory.status}</Badge>
            {memory.is_pinned && <Badge variant="secondary"><Pin className="size-3" />固定</Badge>}
            {memory.sensitivity && memory.sensitivity !== "normal" && (
              <Badge variant="destructive">{memory.sensitivity}</Badge>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1 @xl:justify-end" role="group" aria-label="メモリ操作">
          {!readOnly && memory.status === "active" && (
            <>
              <Button aria-label="固定を切替" title="固定を切替" size="sm" variant="ghost" className="gap-1 px-2" onClick={() => void togglePin(memory)} disabled={busy === memory.id}>
                {memory.is_pinned ? <PinOff className="size-3.5" /> : <Pin className="size-3.5" />}
                <span className="text-xs">{memory.is_pinned ? "固定解除" : "固定"}</span>
              </Button>
              <Button aria-label="編集" title="編集" size="sm" variant="ghost" className="gap-1 px-2" onClick={() => openEdit(memory)}>
                <Pencil className="size-3.5" />
                <span className="text-xs">編集</span>
              </Button>
              {!readPersonalFact(memory) && <Button aria-label="スコープを移動" title="スコープを移動" size="icon-sm" variant="ghost" onClick={() => openMove(memory)}><ArrowRightLeft className="size-3.5" /></Button>}
              {memory.scope_type === "project" && memory.project_id && (
                <Button aria-label="案件情報へ昇格" title="案件情報へ明示昇格" size="icon-sm" variant="ghost" onClick={() => void run(memory.id, () => memoryApi.promote(memory.id, memory.version))} disabled={busy === memory.id}><Send className="size-3.5" /></Button>
              )}
              <Button aria-label="忘却" title="削除（忘却）" size="sm" variant="ghost" className="gap-1 px-2 text-destructive" onClick={() => void forget(memory)} disabled={busy === memory.id}>
                <Trash2 className="size-3.5" />
                <span className="text-xs">削除</span>
              </Button>
            </>
          )}
          <Button aria-label="根拠と履歴" title="根拠と履歴" size="icon-sm" variant="ghost" onClick={() => void explain(memory)} disabled={busy === `explain:${memory.id}`}>
            {busy === `explain:${memory.id}` ? <Loader2 className="size-3.5 animate-spin" /> : <History className="size-3.5" />}
          </Button>
        </div>
      </div>
      <details className="mt-2 text-[11px] text-muted-foreground">
        <summary className="w-fit cursor-pointer select-none hover:text-foreground">詳細</summary>
        <dl className="mt-1.5 grid gap-x-4 gap-y-1 @md:grid-cols-2 @3xl:grid-cols-3">
          <div><dt className="inline font-medium text-foreground">理由: </dt><dd className="inline break-words">{memoryReason(memory)}</dd></div>
          <div><dt className="inline font-medium text-foreground">根拠: </dt><dd className="inline break-all">{evidenceText(memory)}</dd></div>
          <div><dt className="inline font-medium text-foreground">信頼: </dt><dd className="inline">{memory.trust_level ?? "—"} / {Math.round((memory.confidence ?? 0) * 100)}%</dd></div>
          <div><dt className="inline font-medium text-foreground">重要度: </dt><dd className="inline">{memory.importance ?? "—"}</dd></div>
          <div><dt className="inline font-medium text-foreground">作成者: </dt><dd className="inline break-all">{memory.created_by_actor ?? "—"}</dd></div>
          <div><dt className="inline font-medium text-foreground">最終利用: </dt><dd className="inline">{dateTime(memory.last_used_at)}</dd></div>
          <div><dt className="inline font-medium text-foreground">作成: </dt><dd className="inline">{dateTime(memory.created_at)}</dd></div>
          <div><dt className="inline font-medium text-foreground">更新: </dt><dd className="inline">{dateTime(memory.updated_at)}</dd></div>
          <div><dt className="inline font-medium text-foreground">系譜: </dt><dd className="inline break-all">v{memory.version}{memory.supersedes_id ? ` ← ${memory.supersedes_id}` : ""}</dd></div>
        </dl>
      </details>
    </article>
  );

  return (
    <div className="mx-auto w-full max-w-5xl space-y-3">
      {!projectOnly && overview && (
        <section aria-label="メモリ概要" className="space-y-2 rounded-md border bg-muted/10 p-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold">メモリ概要</h3>
              <p className="text-[11px] text-muted-foreground">Dreaming とスコープ別メモリの現在状態</p>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              <Badge variant="secondary">有効 {overview.active_count}</Badge>
            </div>
          </div>
          <dl className="grid gap-x-4 gap-y-1 text-[11px] text-muted-foreground sm:grid-cols-2 lg:grid-cols-3">
            <div><dt className="inline font-medium text-foreground">最終Dreaming: </dt><dd className="inline">{dateTime(overview.last_dreamed_at)}</dd></div>
            <div><dt className="inline font-medium text-foreground">バックフィル: </dt><dd className="inline">{backfillStatus(overview)}</dd></div>
            {overview.last_error && <div className="text-destructive sm:col-span-2 lg:col-span-1"><dt className="inline font-medium">エラー: </dt><dd className="inline break-all">{overview.last_error}</dd></div>}
          </dl>
          <div className="grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr))]">
            {overview.sections.map((section) => {
              const limit = sectionLimits[section.key] ?? OVERVIEW_PREVIEW_SIZE;
              const rest = section.memories.length - limit;
              return (
                <section key={section.key} aria-label={section.label} className="min-w-0 space-y-1.5 rounded border p-2">
                  <div className="flex items-center justify-between gap-2">
                    <h4 className="text-xs font-semibold">{section.label}</h4>
                    <Badge variant="outline">{section.memories.length}</Badge>
                  </div>
                  {section.memories.length > 0 ? (
                    <div className="space-y-2">{section.memories.slice(0, limit).map(renderMemory)}</div>
                  ) : (
                    <p className="text-[11px] text-muted-foreground">メモリはありません。</p>
                  )}
                  {rest > 0 && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="w-full text-xs"
                      onClick={() => setSectionLimits((current) => ({ ...current, [section.key]: limit + OVERVIEW_STEP }))}
                    >
                      もっと見る（残り {rest} 件）
                    </Button>
                  )}
                </section>
              );
            })}
          </div>
        </section>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/20 p-2.5">
        <div className="flex min-w-0 flex-1 flex-col gap-2 sm:max-w-md">
          <SettingsToggleField
            label="自動メモリ（全体）"
            checked={settings?.user_auto_enabled ?? true}
            disabled={readOnly}
            onCheckedChange={(value) => void updateUserToggle(value)}
          />
          {projectId && (
            <SettingsToggleField
              label={`${projectName ?? "このプロジェクト"}の自動メモリ`}
              checked={settings?.project_auto_enabled ?? settings?.user_auto_enabled ?? true}
              disabled={readOnly}
              onCheckedChange={(value) => void updateProjectToggle(value)}
            />
          )}
        </div>
        <div className="flex items-center gap-1">
          {!readOnly && (
            <Button size="sm" variant="outline" onClick={openNew}>
              <Plus className="size-3.5" />追加
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => void Promise.all([mutate(), mutateJobs(), mutateOverview()])}>
            <RefreshCw className="size-3.5" />更新
          </Button>
        </div>
      </div>

      <Tabs value={tab} onValueChange={(value) => { setTab(value as MemoryTab); setListLimit(LIST_PAGE_SIZE); }}>
        <TabsList className="max-w-full overflow-x-auto">
          {visibleTabs.map((value) => (
            <TabsTrigger key={value} value={value}>{TAB_LABELS[value]}</TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {error && (
        <div role="alert" className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <span>{error}。競合の場合は更新して最新版を確認してください。</span>
        </div>
      )}

      {!isLoading && memories.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            aria-label="メモリを絞り込む"
            placeholder="内容・種類で絞り込む"
            value={query}
            onChange={(event) => { setQuery(event.target.value); setListLimit(LIST_PAGE_SIZE); }}
            className="h-8 max-w-xs text-xs"
          />
          <span className="text-xs text-muted-foreground">
            {normalizedQuery ? `${filteredMemories.length} / ${memories.length} 件` : `${memories.length} 件`}
          </span>
        </div>
      )}

      {isLoading ? (
        <div className="flex items-center justify-center py-8 text-sm text-muted-foreground">
          <Loader2 className="mr-2 size-4 animate-spin" />読み込み中...
        </div>
      ) : memories.length === 0 ? (
        <p className="rounded-md border border-dashed p-5 text-center text-sm text-muted-foreground">
          この範囲のメモリはありません。
        </p>
      ) : filteredMemories.length === 0 ? (
        <p className="rounded-md border border-dashed p-5 text-center text-sm text-muted-foreground">
          条件に合うメモリはありません。
        </p>
      ) : (
        <div className="space-y-2">
          {shownMemories.map(renderMemory)}
          {filteredMemories.length > shownMemories.length && (
            <Button size="sm" variant="outline" className="w-full" onClick={() => setListLimit((current) => current + LIST_PAGE_SIZE)}>
              もっと見る（残り {filteredMemories.length - shownMemories.length} 件）
            </Button>
          )}
        </div>
      )}

      {tab === "history" && (jobs.length > 0 || dreamingRuns.length > 0) && (
        <section className="space-y-1.5 rounded-md border p-3">
          {jobs.length > 0 && (
            <div className="space-y-1.5">
              <h4 className="text-xs font-semibold">自動抽出ジョブ</h4>
              {jobs.map((job) => (
                <div key={job.id} className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                  <Badge variant={job.status === "failed" ? "destructive" : "outline"}>{job.status}</Badge>
                  <span>試行 {job.attempts}</span><span>{dateTime(job.created_at)}</span>
                  {job.error && <span className="break-all text-destructive">{job.error}</span>}
                </div>
              ))}
            </div>
          )}
          {dreamingRuns.length > 0 && (
            <div className="space-y-1.5">
              <h4 className="text-xs font-semibold">Dreaming Memory 実行</h4>
              {dreamingRuns.map((run) => (
                <div key={run.id} className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                  <Badge variant={runStatusVariant(run.status)}>{run.status}</Badge>
                  <span>{run.trigger}</span>
                  {run.backfill && <Badge variant="outline">バックフィル</Badge>}
                  <span>抽出 {run.candidate_count ?? 0}</span>
                  <span>変更 {run.mutation_count ?? 0}</span>
                  <span>{dateTime(run.completed_at ?? run.started_at ?? run.created_at)}</span>
                  {run.error && <span className="break-all text-destructive">{run.error}</span>}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      <Dialog open={Boolean(editor)} onOpenChange={(open) => !open && setEditor(null)}>
        <DialogContent size="lg">
          <DialogHeader><DialogTitle>{editor?.memory ? "メモリを編集" : "メモリを追加"}</DialogTitle></DialogHeader>
          {editor && (
            <div className="space-y-3">
              {!editor.memory && editor.scope === "user" && <div className="flex flex-wrap gap-2" role="group" aria-label="登録形式">
                <Button type="button" size="sm" variant={editor.personalFact ? "outline" : "default"} aria-pressed={!editor.personalFact}
                  onClick={() => setEditor({ ...editor, personalFact: undefined })}>通常のメモリ</Button>
                <Button type="button" size="sm" variant={editor.personalFact ? "default" : "outline"} aria-pressed={Boolean(editor.personalFact)}
                  onClick={() => setEditor({ ...editor, personalFact: editor.personalFact ?? { category: "", field: "", value: "", observed_on: "" } })}>個人情報を登録</Button>
              </div>}
              {editor.personalFact ? <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1"><Label htmlFor="personal-category">分類</Label><Input id="personal-category" maxLength={48} value={editor.personalFact.category} disabled={Boolean(editor.memory)} placeholder="身体情報・服装など" onChange={(event) => setEditor({ ...editor, personalFact: { ...editor.personalFact!, category: event.target.value } })} /></div>
                <div className="space-y-1"><Label htmlFor="personal-field">項目</Label><Input id="personal-field" maxLength={80} value={editor.personalFact.field} disabled={Boolean(editor.memory)} placeholder="身長・サイズなど" onChange={(event) => setEditor({ ...editor, personalFact: { ...editor.personalFact!, field: event.target.value } })} /></div>
                <div className="space-y-1"><Label htmlFor="personal-value">値</Label><Input id="personal-value" maxLength={500} value={editor.personalFact.value} onChange={(event) => setEditor({ ...editor, personalFact: { ...editor.personalFact!, value: event.target.value } })} /></div>
                <div className="space-y-1"><Label htmlFor="personal-date">確認日（任意）</Label><Input id="personal-date" type="date" value={editor.personalFact.observed_on} onChange={(event) => setEditor({ ...editor, personalFact: { ...editor.personalFact!, observed_on: event.target.value } })} /></div>
              </div> : <div className="space-y-1"><Label>内容</Label><Textarea rows={4} value={editor.content} onChange={(event) => setEditor({ ...editor, content: event.target.value })} /></div>}
              <div className="grid gap-3 sm:grid-cols-2">
                {!editor.personalFact && <div className="space-y-1"><Label>種類</Label><Input value={editor.memoryType} onChange={(event) => setEditor({ ...editor, memoryType: event.target.value })} /></div>}
                <div className="space-y-1"><Label>重要度（1〜10）</Label><Input type="number" min={1} max={10} value={editor.importance} onChange={(event) => setEditor({ ...editor, importance: Math.max(1, Math.min(10, Number(event.target.value) || 1)) })} /></div>
              </div>
              {!editor.memory && (
                <>
                  <div className="space-y-1"><Label>スコープ</Label><AppSelect className="w-full" disabled={Boolean(editor.personalFact)} value={editor.scope} onChange={(event) => setEditor({ ...editor, scope: event.target.value as MemoryScope, scopeId: event.target.value === "project" ? projectId ?? editor.scopeId : editor.scopeId })}>{Object.entries(SCOPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</AppSelect></div>
                  {!(["global", "user"] as string[]).includes(editor.scope) && <div className="space-y-1"><Label>対象ID</Label><Input value={editor.scopeId} onChange={(event) => setEditor({ ...editor, scopeId: event.target.value })} placeholder={`${SCOPE_LABELS[editor.scope]} ID`} /></div>}
                  <div className="space-y-1"><Label>根拠</Label><Textarea rows={2} value={editor.evidence} onChange={(event) => setEditor({ ...editor, evidence: event.target.value })} placeholder="この記憶の出典や理由" /></div>
                </>
              )}
              <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setEditor(null)}>キャンセル</Button><Button onClick={() => void saveEditor()} disabled={(editor.personalFact ? !factValid(editor.personalFact) : !editor.content.trim()) || busy !== null}>{busy && <Loader2 className="size-3.5 animate-spin" />}保存</Button></div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(moveMemory)} onOpenChange={(open) => !open && setMoveMemory(null)}>
        <DialogContent size="md">
          <DialogHeader><DialogTitle>メモリのスコープを移動</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1"><Label>移動先</Label><AppSelect className="w-full" value={targetScope} onChange={(event) => { const scope = event.target.value as MemoryScope; setTargetScope(scope); if (scope === "project" && projectId) setTargetScopeId(projectId); }}><option value="user">ユーザー</option><option value="project">プロジェクト</option><option value="task">タスク</option><option value="session">セッション</option></AppSelect></div>
            {!(["global", "user"] as string[]).includes(targetScope) && <div className="space-y-1"><Label>対象ID</Label><Input value={targetScopeId} onChange={(event) => setTargetScopeId(event.target.value)} /></div>}
            <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setMoveMemory(null)}>キャンセル</Button><Button onClick={() => void move()} disabled={busy !== null || (!(["global", "user"] as string[]).includes(targetScope) && !targetScopeId.trim())}>移動</Button></div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(lineage)} onOpenChange={(open) => !open && setLineage(null)}>
        <DialogContent size="xl">
          <DialogHeader><DialogTitle>根拠と系譜</DialogTitle></DialogHeader>
          {lineage && <div className="max-h-[60vh] space-y-3 overflow-auto text-sm"><p className="whitespace-pre-wrap">{lineage.memory.content}</p><div className="rounded border p-2 text-xs"><p><strong>根拠:</strong> {evidenceText(lineage.memory)}</p><p><strong>置換前:</strong> {lineage.ancestors.length}件</p><p><strong>置換後:</strong> {lineage.descendants.length}件</p></div>{lineage.ancestors.map((item) => <div key={item.id} className="rounded border-l-2 p-2 text-xs text-muted-foreground">v{item.version} {item.status}: {item.content}</div>)}{lineage.descendants.map((item) => <div key={item.id} className="rounded border-l-2 p-2 text-xs">v{item.version} {item.status}: {item.content}</div>)}</div>}
        </DialogContent>
      </Dialog>
    </div>
  );
}
