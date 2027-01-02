"use client";

import { useRef, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import useSWR, { useSWRConfig } from "swr";
import { useOptionalRuntimeContext } from "@/contexts/runtime-context";
import { agentApi, agentKey, agentPath, agentRequest, AgentApiError, type ConversationCharacter, type AgentRecord, type AgentCatalog } from "@/lib/agents-api";
import { AgentJobs } from "@/components/jobs/job-views";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { AgentField, AgentForm, AgentNotice, AgentSelect, AgentStatus, agentInputClass } from "./agent-fields";
import { AgentRole } from "./agent-role";
import { AgentAssignments } from "./agent-assignments";
import { AgentPolicies } from "./agent-policies";
import { type AgentProjection, type AgentSnapshot } from "./agent-observability";
import { AgentDirectory } from "./agent-directory";
import { AgentThumbnail, AgentThumbnailControl } from "./agent-thumbnail";
import styles from "./agent-workspace.module.css";
import { useIsAdmin } from "@/hooks/use-is-admin";

export const agentPanels = [ ["overview", "概要・有効化"], ["role", "職務・モデル"], ["assignments", "組織・所属"], ["policies", "ポリシー"], ["activity", "活動・要確認"] ] as const;
export type AgentPanel = typeof agentPanels[number][0];
export function agentHref(agent: string | null, panel: AgentPanel = "overview") {
  const params = new URLSearchParams({ tab: "agents" });
  if (agent) { params.set("agent", agent); params.set("panel", panel); }
  return `/operations?${params}`;
}
export function AgentFeatureDisabled({ features }: { features?: Record<string, boolean> }) {
  return <section className="space-y-3 rounded-lg border p-5" data-testid="agent-feature-disabled"><h2 className="text-lg font-semibold">Agent機能はこの実行環境で無効です</h2>
    <p className="text-sm">autonomous_agent_runtime: {String(features?.autonomous_agent_runtime ?? false)}</p>
    <p className="text-sm">Personal / custom 環境では、起動設定で FEATURE_AUTONOMOUS_AGENT_RUNTIME=true を指定し、サーバーを再起動してください。設定情報が未取得の場合も編集できません。</p>
    <p className="text-sm">Enterprise profile ではこの機能は禁止されています。フラグを設定しても制限を解除できません。</p>
  </section>;
}
export function AgentWorkspace() {
  const { mutate } = useSWRConfig();
  const router = useRouter();
  const query = useSearchParams();
  const runtime = useOptionalRuntimeContext();
  const features = runtime?.runtimeFeatures?.application_features;
  const enabled = features?.autonomous_agent_runtime === true;
  const agents = useSWR(enabled ? "agent-list" : null, agentApi.list, { shouldRetryOnError: false });
  // The catalog is administrator-only on the server: a regular user never asks for it (no 403).
  const isAdmin = useIsAdmin();
  const catalog = useSWR(enabled && isAdmin === true ? "agent-catalog" : null, agentApi.catalog, { shouldRetryOnError: false });
  const snapshot = useSWR(enabled ? "agent-live-snapshot" : null, () => agentRequest<AgentSnapshot>("/api/operations/command-center"), { shouldRetryOnError: false });
  const selected = query?.get("agent") ?? null;
  const requested = query?.get("panel");
  const panel = agentPanels.some(([id]) => id === requested) ? requested as AgentPanel : "overview";
  const [creating, setCreating] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const galleryRef = useRef<HTMLDivElement>(null);
  const listVisible = !selected || browsing;
  const canManage = catalog.data?.can_manage === true;
  const thumbnailChanged = async (id: string, artifactId: string | null) => {
    await agents.mutate(current => current ? { ...current, agents: current.agents.map(agent => agent.id === id ? { ...agent, thumbnail_artifact_id: artifactId } : agent) } : current, { revalidate: false });
    await mutate(["agent", id], (current: { agent: AgentRecord } | undefined) => current ? { ...current, agent: { ...current.agent, thumbnail_artifact_id: artifactId } } : current, { revalidate: false });
  };
  const navigate = (id: string | null, next: AgentPanel = "overview") => router.push(agentHref(id, next), { scroll: false });
  if (!enabled) return <AgentFeatureDisabled features={features} />;
  return <div className={`${styles.workspace} flex min-h-0 flex-1 flex-col gap-3`} data-testid="agent-workspace"><header className="flex shrink-0 flex-wrap items-center justify-between gap-2"><div><h1 className="inline-flex items-center gap-1 text-xl font-semibold">エージェント一覧<HelpPopover label="Agent">下書きを作成し、職務・所属・自動化を設定してから有効化します。</HelpPopover></h1></div>
    <div className="flex flex-wrap gap-2"><Button type="button" size="sm" variant="ghost" onClick={() => { void agents.mutate(); void catalog.mutate(); void snapshot.mutate(); }}>一覧を更新</Button>{canManage && <><Button type="button" size="sm" onClick={() => setCreating(true)}>＋ エージェントを追加</Button></>}</div></header>

    <AgentNotice error={agents.error} reload={() => void agents.mutate()} />
    <AgentNotice error={snapshot.error} reload={() => void snapshot.mutate()} />
    {isAdmin === false || catalog.error?.status === 403 ? <p className="text-sm">Agentの管理には管理者権限が必要です。状態の表示のみ利用できます。</p> : <AgentNotice error={catalog.error} reload={() => void catalog.mutate()} />}
    <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">{(["active", "paused", "draft", "retired"] as const).map(state => {
      const count = agents.data?.agents.filter(a => a.state === state).length ?? 0;
      return count > 0 ? <span key={state}><AgentStatus state={state} /> {count}</span> : null;
    })}<span>作業中 {snapshot.data?.summary.working ?? "—"} · 承認待ち {snapshot.data?.summary.awaiting_approval ?? "—"} · 要確認 {snapshot.data?.summary.uncertain ?? "—"}</span></div>
    {creating && canManage && <div className="min-h-0 overflow-y-auto"><AgentCreate onCreated={async id => { await agents.mutate(); setCreating(false); setBrowsing(false); navigate(id, "role"); }} onClose={() => setCreating(false)} /></div>}
    <div ref={galleryRef} className={`flex min-h-0 flex-1 flex-col ${creating ? "hidden" : ""}`}>
      <AgentDirectory agents={agents.data?.agents ?? []} projections={snapshot.data?.agents ?? []} selected={selected} loading={agents.isLoading} failed={!!agents.error} visible={!creating} onShowDetail={() => setBrowsing(false)} onSelect={id => { setBrowsing(false); navigate(id); }} onThumbnailChanged={canManage ? thumbnailChanged : undefined} />
      <Dialog open={!listVisible} onOpenChange={open => { if (!open) setBrowsing(true); }}>
        <DialogContent keepMounted size="4xl" showCloseButton={false} finalFocus={() => { const target = galleryRef.current?.querySelector<HTMLElement>('button[aria-pressed="true"]') ?? galleryRef.current?.querySelector<HTMLElement>('input[type="search"]'); target?.focus({ preventScroll: true }); return false; }} className={`${styles.workspace} ${styles.detail} max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-[1.25rem] border-border/60 p-4 sm:p-5`} overlayClassName={styles.backdrop}>
          <DialogTitle className="sr-only">Agent詳細</DialogTitle>
          <div role="region" aria-label="Agent詳細" className="min-w-0">
        {selected && <><div className="mb-3"><Button type="button" size="sm" variant="ghost" onClick={() => setBrowsing(true)}><ArrowLeft aria-hidden="true" className="size-4" />一覧に戻る</Button></div>
          <AgentDetail key={selected} id={selected} panel={panel} catalog={catalog.data} canManage={canManage} projection={snapshot.data?.agents.find(agent => agent.id === selected)} navigate={next => navigate(selected, next)} onThumbnailChanged={thumbnailChanged} onChanged={() => Promise.all([agents.mutate(), snapshot.mutate()])} /></>
        }
          </div>
        </DialogContent>
      </Dialog>
    </div>
  </div>;
}
function AgentCreate({ onCreated, onClose }: { onCreated: (id: string) => Promise<void>; onClose: () => void }) {
  const [name, setName] = useState(""); const [slug, setSlug] = useState(""); const [job, setJob] = useState(""); const [summary, setSummary] = useState("");
  const [character, setCharacter] = useState(""); const [employment, setEmployment] = useState("active");
  const [key, setKey] = useState(agentKey); const [draft, setDraft] = useState<AgentRecord | null>(null);
  const [createIntent, setCreateIntent] = useState<Parameters<typeof agentApi.create>[0] | null>(null);
  const characters = useSWR("agent-characters", agentApi.characters, { shouldRetryOnError: false });
  return <section className="space-y-3 rounded-lg border p-4"><h2 className="inline-flex items-center gap-1 font-semibold">エージェントを追加 — 1. 基本情報<HelpPopover label="エージェントを追加"><p>下書き → 職務 → 所属 → 自動化（任意） → 確認・有効化。途中で閉じても保存済みの下書きは一覧から再開できます。</p><p>候補は会話用Characterです。Characterは会話の人格・表示を決めるだけで、Agentの職務・権限・実行Profileは変わりません。発信・制作のPersonaとは別のデータです。</p><p>雇用状態は組織上の在籍・契約状態です。Agentの実行状態（下書き・有効・一時停止・退職）とは別に保存されます。</p></HelpPopover></h2>
    <AgentForm label="下書きを保存して職務設定へ" onSave={async () => {
      const body = createIntent ?? { display_name: name.trim(), ...(slug.trim() ? { slug: slug.trim() } : {}), ...(character ? { character_id: character } : {}), idempotency_key: key };
      let agent = draft;
      if (!agent) {
        setCreateIntent(body);
        try { agent = (await agentApi.create(body)).agent; }
        catch (error) { if (error instanceof AgentApiError && error.status === 422) { setCreateIntent(null); setKey(agentKey()); } throw error; }
      }
      setDraft(agent); await agentApi.saveProfile(agent.id, { job_title: job, responsibility_summary: summary, employment_state: employment }); await onCreated(agent.id);
    }}>
      <div className="grid gap-4 md:grid-cols-2"><AgentField label="Agent名"><input className={agentInputClass} required maxLength={160} value={name} disabled={!!draft || !!createIntent} onChange={e => setName(e.target.value)} /></AgentField>
        <AgentField label="slug（任意）"><input className={agentInputClass} maxLength={100} value={slug} disabled={!!draft || !!createIntent} onChange={e => setSlug(e.target.value)} /></AgentField>
        <AgentField label="役職"><input className={agentInputClass} maxLength={160} value={job} onChange={e => setJob(e.target.value)} /></AgentField>
        <AgentField label="責務の概要"><textarea className={agentInputClass} maxLength={10000} value={summary} onChange={e => setSummary(e.target.value)} /></AgentField>
        <AgentSelect label="Character（会話人格・任意）" value={character} disabled={!!draft || !!createIntent} onChange={setCharacter} options={(characters.data ?? []).filter(c => c.is_enabled).map(c => ({ value: c.id, label: c.name }))} />
        <AgentSelect label="雇用状態" value={employment} required onChange={setEmployment} options={[{ value: "active", label: "在籍" }, { value: "contractor", label: "業務委託" }, { value: "on_leave", label: "休職" }, { value: "suspended", label: "停止" }]} /></div>
    </AgentForm><AgentNotice error={characters.error} reload={() => void characters.mutate()} />
    {draft && <p className="text-sm">下書き {draft.display_name} は保存済みです。後続の保存に失敗した場合も同じAgentの設定を再開できます。</p>}
    {createIntent && !draft && <p className="text-sm">作成結果を確認中です。基本情報を固定して同じリクエストを再試行します。基本情報を変更する場合は、閉じて一覧を更新し、保存済みの下書きを確認してください。</p>}
    <Button type="button" variant="ghost" onClick={onClose}>閉じる</Button>
  </section>;
}
/** 保存済みの character_id は会話Character一覧に対して解決する。一覧に無い値は書き換えず未解決と表示する。 */
function characterLabel(id: string | null | undefined, list: ConversationCharacter[] | undefined, failed: boolean) {
  if (!id) return "未選択";
  const found = list?.find(c => c.id === id);
  if (found) return found.is_enabled ? found.name : `${found.name}（無効）`;
  return list ? "未解決（保存済みのIDに対応する会話Characterが見つかりません）" : failed ? "確認できません" : "確認中…";
}
function AgentDetail({ id, panel, catalog, canManage, projection, navigate, onChanged, onThumbnailChanged }: { id: string; panel: AgentPanel; catalog?: AgentCatalog; canManage: boolean; projection?: AgentProjection; navigate: (panel: AgentPanel) => void; onChanged: () => Promise<unknown>; onThumbnailChanged: (id: string, artifactId: string | null) => Promise<void> }) {
  const agent = useSWR(["agent", id], () => agentApi.get(id), { shouldRetryOnError: false });
  const revisions = useSWR(["agent-revisions", id], () => agentApi.revisions(id), { shouldRetryOnError: false });
  const [error, setError] = useState<unknown>(null); const [busy, setBusy] = useState(false);
  const current = [...(revisions.data?.revisions ?? [])].sort((a, b) => b.version - a.version)[0];
  const characters = useSWR(panel === "overview" ? "agent-characters" : null, agentApi.characters, { shouldRetryOnError: false });
  const authority = useSWR(canManage && panel === "overview" ? ["agent-authority", id, current?.id] : null, () => agentRequest<{ authority: { allowed?: boolean; reason?: string; reason_code?: string; effective_capabilities?: string[]; reasons?: string[] } }>(`${agentPath(id)}/effective-authority${current ? `?revision_id=${encodeURIComponent(current.id)}` : ""}`), { shouldRetryOnError: false });
  const reload = async () => { await Promise.all([agent.mutate(), revisions.mutate(), authority.mutate(), onChanged()]); };
  async function transition(state: AgentRecord["state"]) { if (!agent.data) return; setError(null); setBusy(true); try { await agentApi.state(id, state, agent.data.agent.state); await reload(); } catch (e) { setError(e); } finally { setBusy(false); } }
  if (agent.isLoading) return <p>Agent情報を読み込み中…</p>;
  if (!agent.data) return <AgentNotice error={agent.error} reload={() => void agent.mutate()} />;
  const mutable = canManage && agent.data.agent.state !== "retired";
  const jobTitle = projection?.job_title?.trim();
  const differentRole = jobTitle && jobTitle.normalize("NFKC").toLocaleLowerCase("ja") !== agent.data.agent.display_name.trim().normalize("NFKC").toLocaleLowerCase("ja");
  return <div className="min-w-0 space-y-3"><header className="flex items-center gap-3"><div className="relative shrink-0"><AgentThumbnail agent={agent.data.agent} className="size-20 rounded-2xl" compact />{canManage && <AgentThumbnailControl agent={agent.data.agent} onChanged={onThumbnailChanged} cover className="absolute inset-0" />}</div><div className="min-w-0"><h2 className="break-words text-lg font-semibold leading-snug">{agent.data.agent.display_name}</h2>{differentRole && <p className="mt-0.5 break-words text-sm text-muted-foreground">{jobTitle}</p>}<span className="mt-1 inline-block"><AgentStatus state={agent.data.agent.state} /></span></div></header>
    {!!projection?.agent_observability?.uncertain_action_count && <p className="text-sm font-medium text-amber-700 dark:text-amber-300">要確認 {projection.agent_observability.uncertain_action_count}件 — 再実行禁止</p>}
    <nav aria-label="Agentの設定" className="flex gap-1 overflow-x-auto border-b pb-2">{agentPanels.map(([value, label]) => <Button key={value} type="button" size="sm" variant="ghost" className={panel === value ? "bg-accent text-primary" : "text-muted-foreground"} aria-current={panel === value ? "page" : undefined} onClick={() => navigate(value)}>{label}</Button>)}</nav>
    <AgentNotice error={agent.error || revisions.error || error} reload={() => void reload()} />
    {panel === "overview" && <>
      {current && <p className="max-w-3xl whitespace-pre-wrap text-sm leading-relaxed">{current.responsibility_summary || current.mission}</p>}
      <p className="text-sm text-muted-foreground" data-testid="agent-character">Character（会話人格）: {characterLabel(agent.data.agent.character_id, characters.data, !!characters.error)}</p>
      {!current && <p role="status" className="text-sm text-amber-700 dark:text-amber-300">有効化するには「職務・モデル」を設定してください。</p>}
      <AgentNotice error={authority.error} reload={() => void authority.mutate()} />
      {canManage && mutable && <div className="flex flex-wrap gap-2">{agent.data.agent.state === "active" ? <Button type="button" size="sm" variant="secondary" disabled={busy} onClick={() => void transition("paused")}>Agentを一時停止</Button> : <Button type="button" size="sm" disabled={busy || !current} onClick={() => void transition("active")}>Agentを有効化</Button>}<Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => { if (window.confirm("このAgentを退職にします。この操作は取り消せず、再有効化できません。履歴は保持されます。続行しますか？")) void transition("retired"); }}>退職</Button></div>}
    </>}
    {panel === "role" && catalog && !revisions.isLoading && <AgentRole key={current?.id ?? "first"} agent={agent.data.agent} revisions={revisions.data?.revisions ?? []} catalog={catalog} onSaved={() => void reload()} />}
    {panel === "role" && !catalog && <p className="text-sm">管理者向けの職務カタログを取得できません。</p>}
    {panel === "assignments" && <AgentAssignments agentId={id} canManage={mutable} />}
    {panel === "policies" && <>{canManage ? <AgentPolicies agentId={id} canManage={mutable} /> : <p>ポリシーの管理には管理者権限が必要です。</p>}</>}
    {panel === "activity" && <AgentJobs agentId={id} />}
  </div>;
}
