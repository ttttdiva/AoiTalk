"use client";

import Link from "next/link";
import { HelpPopover } from "@/components/ui/help-popover";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  AgentApiError,
  agentApi,
  agentKey,
  type AgentDelegatePolicy,
  type AgentModelOverrides as AgentModelOverridesValue,
  type AgentRecord,
  type AgentCatalog,
  type AgentRevision,
} from "@/lib/agents-api";
import { AgentCheck, AgentField, AgentForm, AgentNotice, AgentSelect, agentInputClass } from "./agent-fields";
import { capabilityLabel, capabilityTitle } from "./agent-capability-labels";
import { AgentDelegatePicker, AgentModelOverrides, AgentToolPicker, overridesSummary, sameJson } from "./agent-model-overrides";

const EMPTY_POLICY: AgentDelegatePolicy = { agents: [] };

function AgentPermissionControls({ agent, canManage, onSaved }: { agent: AgentRecord; canManage: boolean; onSaved: () => void }) {
  const [confirmation, setConfirmation] = useState<{ prop: unknown; generation: number; value: boolean | null }>(
    () => ({ prop: agent.permission_controls_enabled, generation: 0, value: null }),
  );
  if (!Object.is(confirmation.prop, agent.permission_controls_enabled)) {
    setConfirmation({ prop: agent.permission_controls_enabled, generation: confirmation.generation + 1, value: null });
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const pending = useRef(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const confirmed = Object.is(confirmation.prop, agent.permission_controls_enabled)
    ? confirmation.value ?? agent.permission_controls_enabled : agent.permission_controls_enabled;
  const enabled = typeof confirmed === "boolean" ? confirmed : null;
  const editable = canManage && agent.state !== "retired";
  async function update(value: boolean) {
    if (!editable || pending.current) return;
    const generation = confirmation.generation;
    pending.current = true; setBusy(true); setError(null);
    try {
      await agentApi.permissionControls(agent.id, { permission_controls_enabled: value });
      const readback = await agentApi.get(agent.id);
      if (readback.agent?.id !== agent.id || readback.agent.permission_controls_enabled !== value) throw new AgentApiError(0);
      if (active.current) {
        const value = readback.agent.permission_controls_enabled;
        setConfirmation(current => current.generation === generation ? { ...current, value } : current);
        onSaved();
      }
    } catch (failure) {
      if (active.current) setError(failure);
    } finally {
      pending.current = false;
      if (active.current) setBusy(false);
    }
  }
  return <div className="space-y-2 rounded-lg border p-3 text-sm">
    <h4 className="font-medium">Agent 個別の権限制限</h4>
    <p>状態: {enabled === null ? "不明（制限を有効として扱います）" : enabled ? "ON（適用中）" : "OFF（適用しません）"}</p>
    <p>OFF では保存された tool・委任先・権限上限を適用しません。設定値は保持され、ON にすると再び適用されます。</p>
    <p>ログイン、他ユーザーのデータ、Space、予算、実行範囲、外部操作の承認は引き続き制限されます。未登録の tool や利用できない機能・実行環境は有効になりません。</p>
    {enabled !== true && <Button type="button" variant="outline" disabled={!editable || busy} onClick={() => void update(true)}>制限をONにする</Button>}{" "}
    {enabled !== false && <Button type="button" variant="outline" disabled={!editable || busy} onClick={() => void update(false)}>制限をOFFにする</Button>}
    {busy && <p role="status">保存して確認中…</p>}
    <AgentNotice error={error} reload={onSaved} />
  </div>;
}


export function AgentRole({ agent, revisions, catalog, onSaved }: { agent: AgentRecord; revisions: AgentRevision[]; catalog: AgentCatalog; onSaved: (revision?: AgentRevision) => void }) {
  const current = [...revisions].sort((a, b) => b.version - a.version)[0];
  const [name, setName] = useState(current?.display_name ?? agent.display_name);
  const [mission, setMission] = useState("");
  const [summary, setSummary] = useState("");
  const [instructions, setInstructions] = useState("");
  const [bodyState, setBodyState] = useState<{ id?: string; status: "loading" | "ready" | "error"; mission: string; summary: string; instructions: string }>({ status: "loading", mission: "", summary: "", instructions: "" });
  const [bodyRetry, setBodyRetry] = useState(0);
  useEffect(() => {
    let active = true;
    if (!current) { setBodyState({ status: "ready", mission: "", summary: "", instructions: "" }); return; }
    setBodyState({ id: current.id, status: "loading", mission: "", summary: "", instructions: "" });
    agentApi.editableRevision(agent.id, current.id).then(body => {
      if (!active) return;
      setMission(body.mission); setSummary(body.responsibility_summary); setInstructions(body.operational_instructions);
      setBodyState({ id: current.id, status: "ready", mission: body.mission, summary: body.responsibility_summary, instructions: body.operational_instructions });
    }).catch(() => { if (active) setBodyState({ id: current.id, status: "error", mission: "", summary: "", instructions: "" }); });
    return () => { active = false; };
  }, [agent.id, current?.id, bodyRetry]);
  const bodyReady = bodyState.status === "ready" && bodyState.id === current?.id;
  const [overrides, setOverrides] = useState<AgentModelOverridesValue>(current?.model_overrides ?? {});
  const [toolIds, setToolIds] = useState<string[]>(current?.tool_ids ?? current?.capability_ceiling ?? []);
  const [delegatePolicy, setDelegatePolicy] = useState<AgentDelegatePolicy>(current?.delegate_policy ? { agents: current.delegate_policy.agents } : EMPTY_POLICY);
  const [capabilities, setCapabilities] = useState(current?.capability_ceiling ?? []);
  const [runBudget, setRunBudget] = useState(String(current?.budget_policy.max_run_cost_micros ?? ""));
  const [dailyBudget, setDailyBudget] = useState(String(current?.budget_policy.max_daily_cost_micros ?? ""));
  const [currency, setCurrency] = useState(current?.budget_policy.currency ?? "");
  const [parallel, setParallel] = useState(String(current?.concurrency_policy.max_parallel_runs ?? ""));
  const [key] = useState(agentKey);
  const edited = <T,>(set: (value: T) => void) => (value: T) => { set(value); };
  const toggle = (items: string[], id: string, checked: boolean) => checked ? [...items, id] : items.filter(x => x !== id);
  const policy = delegatePolicy;
  const modelsChanged = !sameJson(overrides, current?.model_overrides ?? {});
  const toolsChanged = !sameJson(toolIds, current?.tool_ids ?? current?.capability_ceiling ?? []);
  const policyChanged = !sameJson(policy, current?.delegate_policy ?? EMPTY_POLICY);
  const changes = [
    ["表示名", current?.display_name, name],
    ...(bodyReady ? [["ミッション", bodyState.mission, mission], ["責務", bodyState.summary, summary], ["業務指示", bodyState.instructions, instructions]] : []),
    ["モデル", overridesSummary(current?.model_overrides), modelsChanged ? overridesSummary(overrides) : overridesSummary(current?.model_overrides)],
    ["使う tool", (current?.tool_ids ?? []).join(", "), toolsChanged ? toolIds.join(", ") : (current?.tool_ids ?? []).join(", ")],
    ["委任先", JSON.stringify(current?.delegate_policy ?? null), policyChanged ? JSON.stringify(policy) : JSON.stringify(current?.delegate_policy ?? null)],
    ["権限上限", current?.capability_ceiling.map(capabilityLabel).join(", "), capabilities.map(capabilityLabel).join(", ")],
    ["1実行の予算", String(current?.budget_policy.max_run_cost_micros ?? ""), runBudget],
    ["日次予算", String(current?.budget_policy.max_daily_cost_micros ?? ""), dailyBudget],
    ["予算通貨", current?.budget_policy.currency ?? "", currency],
    ["同時実行数", String(current?.concurrency_policy.max_parallel_runs ?? ""), parallel],
  ].filter(([, before, after]) => before !== after);
  return <section className="space-y-4"><h3 className="inline-flex items-center gap-1 text-lg font-semibold">職務・モデル — {current ? `現在 v${current.version}` : "未設定"}<HelpPopover label="職務・モデル"><p>Agent のモデル候補は順序付きで保持され、実行時には1候補を使用します。ほかの Agent には、tool で仕事を任せます。</p><p data-testid="agent-model-settings-hint">役割ごとのモデルは、何も選ばなければ{" "}<Link className="underline underline-offset-2" href="/settings/llm-model">設定 → 言語モデル → モデル</Link>{" "}の全体の表を使います。</p><p>未設定の予算・通貨・同時実行数は空欄のまま保持します。変更した項目だけを保存し、設定済みの項目を空欄に戻すとその指定を解除します。</p></HelpPopover></h3>
    {agent.is_default_chat_agent ? <p className="rounded-lg border bg-muted/40 p-3 text-sm">この Agent は、普通の Chat を受け持つ既定の Agent です。ここでの変更は Chat にも反映されます。</p> : null}
    <AgentPermissionControls key={agent.id} agent={agent} canManage={catalog.can_manage} onSaved={() => onSaved()} />
    <AgentForm label={`新しい職務 revision v${(current?.version ?? 0) + 1} を保存`} disabled={!catalog.can_manage || agent.state === "retired"} reload={() => onSaved()} onSave={async () => {
      const budget = { ...current?.budget_policy };
      const concurrency = { ...current?.concurrency_policy };
      // A revision carries all existing policy keys. Only edited fields change.
      if (runBudget !== String(current?.budget_policy.max_run_cost_micros ?? "")) {
        if (runBudget) budget.max_run_cost_micros = Number(runBudget); else delete budget.max_run_cost_micros;
      }
      if (dailyBudget !== String(current?.budget_policy.max_daily_cost_micros ?? "")) {
        if (dailyBudget) budget.max_daily_cost_micros = Number(dailyBudget); else delete budget.max_daily_cost_micros;
      }
      if (currency !== (current?.budget_policy.currency ?? "")) {
        if (currency) budget.currency = currency; else delete budget.currency;
      }
      if (parallel !== String(current?.concurrency_policy.max_parallel_runs ?? "")) {
        if (parallel) concurrency.max_parallel_runs = Number(parallel); else delete concurrency.max_parallel_runs;
      }
      const result = await agentApi.revision(agent.id, { display_name: name.trim(),
        // Only the texts changed from the ones read: the server keeps an omitted text from the previous version.
        ...(bodyReady && mission !== bodyState.mission ? { mission } : {}),
        ...(bodyReady && summary !== bodyState.summary ? { responsibility_summary: summary } : {}),
        ...(bodyReady && instructions !== bodyState.instructions ? { operational_instructions: instructions } : {}),
        capability_ceiling: capabilities,
        model_overrides: overrides,
        tool_ids: toolIds,
        delegate_policy: policy,
        budget_policy: budget,
        concurrency_policy: concurrency,
        ...(current?.wake_policy ? { wake_policy: current.wake_policy } : {}), version: (current?.version ?? 0) + 1, idempotency_key: key }); onSaved(result.revision);
    }}>
      <div className="grid gap-4 md:grid-cols-2">
        <AgentField label="職務の表示名"><input className={agentInputClass} required maxLength={160} value={name} onChange={e => edited(setName)(e.target.value)} /></AgentField>
        <AgentField label="ミッション"><textarea disabled={!bodyReady} className={agentInputClass} maxLength={10000} value={mission} onChange={e => edited(setMission)(e.target.value)} /></AgentField>
        <AgentField label="役割・期待する動作（責務）"><textarea disabled={!bodyReady} className={agentInputClass} maxLength={10000} value={summary} onChange={e => edited(setSummary)(e.target.value)} /></AgentField>
        <AgentField label="システムプロンプト用の業務指示"><textarea disabled={!bodyReady} className={agentInputClass} rows={5} maxLength={30000} value={instructions} onChange={e => edited(setInstructions)(e.target.value)} /></AgentField>
      </div>
      {bodyState.status === "error" && <p role="alert">本文を読み込めませんでした <Button type="button" variant="outline" onClick={() => setBodyRetry(n => n + 1)}>再読み込み</Button></p>}
      <AgentModelOverrides disabled={!catalog.can_manage || agent.state === "retired"} overrides={overrides} effective={current?.effective_model_routes} onChange={edited(setOverrides)} />
      <AgentToolPicker toolIds={toolIds} capabilities={capabilities} onChange={edited(setToolIds)} />
      {toolIds.includes("delegate") ? <AgentDelegatePicker agentId={agent.id} policy={delegatePolicy} onChange={edited(setDelegatePolicy)} /> : null}
      <fieldset className="space-y-2"><legend className="mb-2 text-sm font-medium">権限上限（組織・所属・実行時の制限がさらに適用されます）</legend>{catalog.capabilities.map(c => <AgentCheck key={c.id} label={capabilityLabel(c.id)} title={capabilityTitle(c)} checked={capabilities.includes(c.id)} onChange={checked => edited(setCapabilities)(toggle(capabilities, c.id, checked))} />)}</fieldset>
      <div className="grid gap-4 md:grid-cols-4">
        <AgentField label="1実行の予算上限（百万分の1通貨単位）"><input type="number" min={0} step={1} className={agentInputClass} value={runBudget} onChange={e => edited(setRunBudget)(e.target.value)} /></AgentField>
        <AgentField label="1日の予算上限（百万分の1通貨単位）"><input type="number" min={0} step={1} className={agentInputClass} value={dailyBudget} onChange={e => edited(setDailyBudget)(e.target.value)} /></AgentField>
        <AgentSelect label="予算通貨" value={currency} options={[{ value: "JPY", label: "JPY" }, { value: "USD", label: "USD" }]} onChange={edited(setCurrency)} />
        <AgentField label="最大同時実行数"><input className={agentInputClass} type="number" min={1} max={100} value={parallel} onChange={e => edited(setParallel)(e.target.value)} /></AgentField>
      </div>
      <div className="rounded-lg border p-3 text-sm"><h4 className="font-medium">変更内容の確認</h4><dl className="mt-2 space-y-2">{changes.map(([label, before, after]) => <div key={label}><dt>{label}</dt><dd className="whitespace-pre-wrap break-words text-muted-foreground">{before || "未設定"} → {after || "未設定"}</dd></div>)}</dl>
        <p className="my-3">実行中の仕事は既存の正確な revision を使い続けます。自動化の設定も、参照する revision を明示的に更新するまで変わりません。</p>
      </div>
    </AgentForm>
    <details><summary>職務 revision 履歴（{revisions.length}件）</summary><ul className="space-y-1 text-sm">{revisions.map(r => <li key={r.id}>v{r.version} · {r.display_name} · {overridesSummary(r.model_overrides)} · {r.id}</li>)}</ul></details>
  </section>;
}
