"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { ChatModelPicker, ProviderMark } from "@/components/chat/chat-model-picker";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { HelpPopover } from "@/components/ui/help-popover";
import { AgentToolPicker } from "@/components/operations/agents/agent-model-overrides";
import { agentHref } from "@/components/operations/agents/agent-workspace";
import { useRouteOptions } from "@/components/operations/agents/route-options";
import { getModelEffortOptionsFromCatalog } from "@/lib/chat-session-route";
import { effortLabel } from "@/lib/effort-labels";
import { isChatUsableModel } from "@/lib/model-purpose";
import { hasRouteBilling, parseBillingModelValue } from "@/lib/model-role-billing";
import type { ModelRoute } from "@/lib/model-roles-api";
import type { AgentRevision, AgentToolCatalogEntry } from "@/lib/agents-api";
import { readEditable } from "./agent-graph-data";
import { concurrencyLabel, delegateMode, hasOwnModel, isNewId, lockReason, sameChatRoute, REDACTION_MARKER, stateLabel, TEXT_FIELDS, TEXT_LABELS, TEXT_LIMITS, type AgentEdit, type ChatRouteList, type Effective, type MapGroup, type MapTeam, type TextField } from "./agent-graph-model";
import type { ModelChip } from "./agent-graph-canvas";
import "./agent-graph-team-inspector.css";
import { ChatRoutesSection, SpecialtyRoutesSection, type RouteView, type SpecialtyRouteRow } from "./agent-graph-chat-routes";

/**
 * The model chip and the chat model picker (提供元 → モデル → effort), the same parts and words as the Chat page.
 * `row`: one row of the 会話の経路 (the chip shows 「提供元 · モデル」 and the picker replaces that row only).
 * `add`: 「選ぶと足す」 — the chosen model (and strength) is added when the panel closes; routes already in `exclude`
 * are not offered.
 */
export function AgentModelPicker({ route, chip, disabled, onChange, onClear, row, add }: {
  route: ModelRoute | null; chip: ModelChip | null; disabled?: boolean; onChange: (route: ModelRoute) => void;
  /** Shown while the Agent has its own model: 「全体の決まりに従う（指定を外す）」. */ onClear?: () => void;
  row?: { label: string; note: string };
  add?: { label: string; note: string; exclude: ModelRoute[] };
}) {
  const { models, providers } = useRouteOptions();
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState<Extract<ModelRoute, { kind: "llm" }> | null>(null);
  const pendingRef = useRef<Extract<ModelRoute, { kind: "llm" }> | null>(null);
  const llm = add ? pending : route?.kind === "llm" ? route : null;
  const exclude = add?.exclude;
  const efforts = useCallback((provider: string, model: string) => getModelEffortOptionsFromCatalog(models.data, provider, model), [models.data]);
  // A model is left out of 「足す」 only when every strength of it (and 既定) is in the list already.
  const taken = useCallback((candidate: ModelRoute) => !!exclude?.some(item => sameChatRoute(item, candidate)), [exclude]);
  const modelsFor = useMemo(() => (id: string) => (providers.find(provider => provider.id === id)?.models ?? []).filter(model => model.selection_kind !== "routing_profile" && isChatUsableModel(model)
    && !(exclude?.length && (hasRouteBilling(id) ? [undefined, "paid" as const] : [undefined]).every(billing => ["", ...efforts(id, model.id)].every(effort => taken({ kind: "llm", provider: id, model: model.id, effort: effort || null, ...(billing ? { billing } : {}) }))))), [providers, exclude, efforts, taken]);
  const effortOptions = (llm ? efforts(llm.provider, llm.model) : []).map(value => ({ value, label: effortLabel(value) }));
  const options = [{ value: "", label: "既定" }, ...effortOptions].filter(option => !add || !llm || !taken({ ...llm, effort: option.value || null }));
  const setOpenAndAdd = (next: boolean) => {
    if (!next && add && pendingRef.current) { const picked = pendingRef.current; pendingRef.current = null; setPending(null); if (!taken(picked)) onChange(picked); }
    setOpen(next);
  };
  const title = add ? add.label : `${row ? row.label : chip ? `${chip.providerLabel} · ${chip.name}` : "モデル"}${chip?.effort ? `（${chip.effort}）` : ""}${row ? "" : onClear ? "（この Agent だけの指定）" : "（全体の決まりから）"}`;
  return <ChatModelPicker
    scopeKey="agent-map"
    providers={providers}
    modelsFor={modelsFor}
    selection={llm ? { provider: llm.provider, model: llm.model, billing: llm.billing === "paid" ? "paid" : null } : null}
    onSelect={(provider, value) => {
      const parsed = parseBillingModelValue(value);
      const next: Extract<ModelRoute, { kind: "llm" }> = { kind: "llm", provider, model: parsed.model, ...(parsed.billing ? { billing: "paid" as const } : {}), effort: null };
      if (add) { const free = taken(next) ? ["", ...efforts(provider, parsed.model)].find(effort => !taken({ ...next, effort: effort || null })) : ""; const first = { ...next, effort: free || null }; pendingRef.current = first; setPending(first); return true; }
      onChange(next); return true;
    }}
    effort={{ options, value: llm?.effort ?? "", unsupported: !!llm && effortOptions.length === 0, disabled: !llm, pending: !models.data && !models.error,
      onChange: value => {
        if (add) { if (pendingRef.current) { pendingRef.current = { ...pendingRef.current, effort: value || null }; setPending(pendingRef.current); } return; }
        if (llm) onChange({ ...llm, effort: value || null }); setOpen(false);
      } }}
    status={models.error && !models.data ? "error" : models.data ? "ready" : "loading"}
    stale={false}
    onRetry={() => void models.mutate()}
    scopeNote={<span className="ag-picker-scope">{add ? add.note : row ? row.note : onClear ? <><span>この Agent だけの指定です。保存で新しい版になります。</span><button type="button" className="ag-clear-model" onClick={() => { onClear(); setOpen(false); }}>全体の決まりに従う（指定を外す）</button></> : "いまは全体の決まり（経路と実行手段）のモデルです。選ぶと、この Agent だけの指定になります。"}</span>}
    chip={add ? { name: add.label, effort: null, paid: false, providerId: "", providerLabel: "", title }
      : { name: row ? row.label : chip?.name ?? "全体の決まり", effort: chip?.effort ?? null, paid: !row && llm?.billing === "paid", providerId: chip?.providerId ?? "", providerLabel: chip?.providerLabel ?? "", title }}
    disabled={disabled}
    open={open} onOpenChange={setOpenAndAdd}
  />;
}

type InspectorProps = {
  agent: Effective;
  revision: AgentRevision | null;
  edit: AgentEdit | undefined;
  list: Effective[];
  group: MapGroup | undefined;
  teams: MapTeam[];
  /** The first chat route (shown for an Agent of the 成人向けチーム while the team cannot be read). */
  route: ModelRoute | null;
  /** The 成人向けチーム's routes (null while they cannot be read). */
  specialtyRows: SpecialtyRouteRow[] | null;
  /** 会話の経路: the Agent's own lists (draft), what it uses while following the global rules, and where 「この Agent の経路」 starts. */
  chatRoutes: { own: ChatRouteList | null; inherited: ChatRouteList | null; initial: ChatRouteList | null };
  /** Standard supervisor Job preview; null means this agent does not use the automatic supervisor rule. */
  supervisorRoutes?: ModelRoute[] | null;
  describeRoute: (route: ModelRoute) => RouteView;
  onChatRoutes: (list: ChatRouteList) => void;
  tools: AgentToolCatalogEntry[];
  ownerName: string;
  onEdit: (patch: Partial<AgentEdit>) => void;
  onClearModel: () => void;
  onScope: (scope: "any" | "list") => void;
  onRemoveTarget: (target: string) => void;
  onTeam: (teamId: string | null) => void;
  onDuplicate: () => void;
  onSelectAgent: (id: string) => void;
  onOpenPrompt: () => void;
  onOpenTools: () => void;
};

export function AgentInspector({ agent, revision, edit, list, group, teams, route, specialtyRows, chatRoutes, supervisorRoutes, describeRoute, onChatRoutes, tools, ownerName, onEdit, onClearModel, onScope, onRemoveTarget, onTeam, onDuplicate, onSelectAgent, onOpenPrompt, onOpenTools }: InspectorProps) {
  const lock = lockReason(agent);
  const mode = delegateMode(agent);
  const byId = new Map(list.map(item => [item.id, item]));
  const toolLabel = (id: string) => tools.find(tool => tool.id === id)?.label ?? id;
  const missingDelegate = mode.kind === "list" && !mode.hasTool;
  const retired = agent.state === "retired";
  const savedOwn = !agent.isNew && !!revision?.model_overrides?.chat?.routes?.length;
  const specialty = !!agent.specialty;
  const preview = (field: TextField) => edit?.texts?.[field] ?? (edit?.textBase?.[field] ?? (field === "responsibility_summary" ? revision?.responsibility_summary : field === "mission" ? revision?.mission : revision?.operational_instructions) ?? "");
  const concurrency = concurrencyLabel(agent.concurrencyPolicy);
  return <>
    <h3>
      <input className="ag-title-input" aria-label="Agent の名前" value={agent.name} maxLength={160} disabled={retired} onChange={event => onEdit({ name: event.target.value })} />
    </h3>
    <p className="sub">{group?.name ?? "チーム未所属"} · {agent.isNew ? "新しい Agent（保存すると作られます）" : agent.version ? `v${agent.version}` : "版なし"}{concurrency ? ` · ${concurrency}` : ""} · 持ち主 {ownerName}</p>

    {supervisorRoutes != null && <section data-testid="supervisor-job-routes">
      <h4>統括のJobモデル（自動選択）</h4>
      <p className="hint">標準Jobの参考候補です。適性・一時優先・利用枠・稼働状況により、実行時に選択・フォールバックします。下の会話の経路とは別です。</p>
      {supervisorRoutes.length ? <ol className="ag-supervisor-preview">{supervisorRoutes.slice(0, 5).map((route, index) => { const view = describeRoute(route); return <li key={index}>{view.label}{view.effort ? `（${view.effort}）` : ""}</li>; })}</ol> : <p className="hint">参考候補は取得できていません。</p>}
      <a className="linkbtn" href="/settings/agent-composition?view=routes">経路と実行手段 →</a>
    </section>}
    {specialty ? <SpecialtyRoutesSection rows={specialtyRows} fallback={route ? describeRoute(route) : null} ownModel={hasOwnModel(agent)} savedOwn={savedOwn} disabled={retired} onClearOwn={onClearModel} />
      : <ChatRoutesSection own={chatRoutes.own} inherited={chatRoutes.inherited} initial={chatRoutes.initial} describe={describeRoute} disabled={retired} onChange={onChatRoutes} onClear={onClearModel} />}

    <section>
      <h4>システムプロンプト（職務・指示文）</h4>
      <button type="button" className="ag-prompt-preview" onClick={onOpenPrompt} disabled={retired}>
        {TEXT_FIELDS.map(field => <span key={field} className="ag-prompt-line"><b>{TEXT_LABELS[field]}</b>{(edit?.texts?.[field] !== undefined && edit.texts[field] !== edit.textBase?.[field]) && <i className="ag-dirty-inline">変更あり</i>}<span>{preview(field).replaceAll(REDACTION_MARKER, "…").slice(0, 90) || "（なし）"}</span></span>)}
        <span className="ag-prompt-open">⤢ 広げて編集</span>
      </button>
    </section>

    <section>
      <h4>依頼できる相手<HelpPopover label="依頼できる相手">箱の右の丸から相手の箱へドラッグすると、依頼できる線を引けます。線を選んで「✕ 外す」か Delete で外します。保存すると、この Agent の新しい版の delegate_policy になります。</HelpPopover></h4>
      {lock ? <p className="why neutral">{lock}</p> : mode.kind === "none" ? <p className="why attn">版の設定が揃っていないため、いまは誰にも依頼できません。線を引くと、依頼できる相手の設定を持つ新しい版になります。</p> : <>
        <div className="seg ag-scope-seg" role="radiogroup" aria-label="依頼できる相手の範囲">
          <button type="button" role="radio" aria-checked={mode.kind === "list"} onClick={() => mode.kind !== "list" && onScope("list")}>線でつないだ相手だけ</button>
          <button type="button" role="radio" aria-checked={mode.kind === "any" || mode.kind === "legacy"} onClick={() => mode.kind === "list" && onScope("any")}>自分の Agent なら誰にでも</button>
        </div>
        {(mode.kind === "any" || mode.kind === "legacy") && <p className="hint">{mode.kind === "legacy" ? "旧い版のため、" : ""}持ち主が同じ有効な Agent すべてに依頼できます。図では、この Agent を選んだときだけ点線で相手を示します。「線でつないだ相手だけ」に切り替えると、いまの相手がそのまま線になります。</p>}
        {missingDelegate && mode.kind === "list" && mode.agents.length > 0 && <p className="why attn">道具に delegate が無いため、線があっても依頼できません。線を引き直すか、道具で delegate を選ぶと使えます。</p>}
        {mode.kind === "list" && (mode.agents.length ? <ul className="list ag-targets">{mode.agents.map(id => { const target = byId.get(id); return <li key={id}>
          <button type="button" className="linkbtn grow" onClick={() => target && onSelectAgent(id)}>→ {target?.name ?? "見えない Agent（別の持ち主・退職など）"}</button>
          {target && target.state !== "active" && <span className="badge warn">{stateLabel(target.state)}</span>}
          <button type="button" className="icon-btn" aria-label={`${target?.name ?? "相手"} への線を外す`} onClick={() => onRemoveTarget(id)}>✕</button>
        </li>; })}</ul> : <p className="hint">まだ線がありません。箱の右の丸から相手へドラッグします。</p>)}
      </>}
    </section>

    <section>
      <h4>道具</h4>
      <p className="ag-tools">{(agent.toolIds ?? []).length ? (agent.toolIds ?? []).map(toolLabel).join("・") : agent.legacy ? "旧い版（権限上限に従う）" : "なし"}</p>
      <div className="act tight"><button type="button" className="tb-btn" onClick={onOpenTools} disabled={!!lock}>道具を選ぶ</button></div>
    </section>

    <section>
      <h4>チーム・状態</h4>
      <div className="fld"><span>チーム</span>{group?.locked ? <span className="hint" title="役割で決まるまとまりです">{group.name}（固定）</span> :
        <AppSelect className="am-select grow" aria-label="チーム" value={teams.find(team => team.members.some(member => member.agent_id === agent.id))?.id ?? ""} onValueChange={value => onTeam(value || null)}>
          <option value="">（チーム未所属）</option>{teams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}
        </AppSelect>}</div>
      <div className="fld"><span>状態</span><span className="am-inline-action"><span className={`st ${agent.state === "active" ? "ready" : "neutral"}`}>{stateLabel(agent.state)}</span>
        {agent.isDefault ? <span className="hint">会話の既定の Agent は止められません</span> : retired ? null : agent.isNew ? <label className="ag-check"><Checkbox checked={agent.state === "active"} onCheckedChange={value => onEdit({ state: value === true ? "active" : "paused" })} />保存したら有効にする</label>
          : agent.state === "active" ? <button type="button" className="tb-btn" onClick={() => onEdit({ state: "paused" })}>一時停止する</button>
          : <button type="button" className="tb-btn" disabled={!agent.version && !agent.isNew} title={!agent.version ? "版が無いと有効にできません" : undefined} onClick={() => onEdit({ state: "active" })}>有効にする</button>}</span></div>
    </section>

    <section className="act">
      {!agent.isNew && !retired && <button type="button" className="tb-btn" onClick={onDuplicate}>複製</button>}
      {!agent.isNew && <Link className="linkbtn ag-edit-link" href={agentHref(agent.id, "role")}>役割ごとのモデル（計画・作業・レビューなど）・権限上限・予算・所属は Agent の編集で →</Link>}
    </section>
  </>;
}

/** Team membership is edited only in the map draft. */
export function TeamInspector({ group, team, teams, unsaved = false, focusName = false, onNameFocused, collapsed, onChange, onRemove, onToggle, onSelectAgent, names, retiredNames, models }: { group: MapGroup; team: MapTeam | undefined; teams: MapTeam[]; unsaved?: boolean; focusName?: boolean; onNameFocused?: () => void; collapsed: boolean; onChange: (team: MapTeam) => void; onRemove: () => void; onToggle: () => void; onSelectAgent: (id: string) => void; names: Map<string, string>; retiredNames: Map<string, string>; models: Map<string, ModelChip | null> }) {
  const [editing, setEditing] = useState<string | null>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => { if (!focusName) return; nameInput.current?.focus(); nameInput.current?.select(); onNameFocused?.(); }, [focusName, onNameFocused]);
  const roles = [["leader", "リーダー"], ["worker", "作業"], ["reviewer", "レビュー"], ["verifier", "検証"]] as const;
  const retiredCount = team ? new Set(team.members.filter(member => retiredNames.has(member.agent_id)).map(member => member.agent_id)).size : 0;
  return <>
    <h3>{team ? <input ref={nameInput} className="ag-title-input" aria-label="チームの名前" value={team.name} maxLength={80} onChange={event => onChange({ ...team, name: event.target.value })} /> : group.name}</h3>
    <p className="sub">{group.note && <>{group.note} · </>}{team ? new Set(team.members.map(member => member.agent_id)).size : group.members.length} 件{retiredCount > 0 && `（退職 ${retiredCount} 件）`}{unsaved ? " · 保存すると作られます" : ""}</p>
    {team ? <>
      <label>説明<textarea className="w-full rounded-md border border-input bg-background px-2 py-1" aria-label="チームの説明" value={team.description ?? ""} onChange={event => onChange({ ...team, description: event.target.value || null })} /></label>
      {roles.map(([role, title]) => {
        const members = team.members.filter(member => member.role === role).sort((a, b) => a.sort_order - b.sort_order);
        const update = (next: typeof team.members) => onChange({ ...team, members: [...team.members.filter(member => member.role !== role), ...next.map((member, index) => ({ ...member, sort_order: index }))] });
        return <section key={role} data-role={role}><h4><span className={`ag-role ${role === "leader" ? "lead" : role === "worker" ? "work" : role === "reviewer" ? "review" : "verify"}`}>{title}</span> {members.length}</h4>
          {!members.length && <p className="hint">まだいません。</p>}
          {members.map((member, index) => {
            const retired = retiredNames.has(member.agent_id);
            const name = names.get(member.agent_id) ?? retiredNames.get(member.agent_id) ?? "（不明な Agent）";
            const uses = teams.filter(item => item.members.some(m => m.agent_id === member.agent_id)).length;
            const concurrent = team.members.filter(m => m.agent_id === member.agent_id && m.role !== role).length;
            const model = models.get(member.agent_id);
            const key = `${role}:${member.agent_id}`;
            const isEditing = editing === key;
            return <div className="ag-team-member" key={member.agent_id}>
              <div className="ag-team-member-main">{retired ? <span className="ag-team-member-name">{name}</span> : <button type="button" className="linkbtn ag-team-member-name" onClick={() => onSelectAgent(member.agent_id)}>{name}</button>}{retired && <span className="ag-team-member-meta">（退職）</span>}
                {uses > 1 && <span className="ag-team-member-meta">（共有・{uses} チーム）</span>}{concurrent > 0 && <span className="ag-team-member-meta">（兼任）</span>}{member.label && <span className="ag-team-member-label">{member.label}</span>}
              </div>
              {model ? <span className={`ag-chip ${model.own ? "own" : "inherit"}`} title={model.title ?? `${model.providerLabel} · ${model.name}${model.effort ? `（${model.effort}）` : ""}`}><ProviderMark id={model.providerId} label={model.providerLabel} className="size-4 text-[9px]" /><span className="ag-chip-name">{model.name}</span>{model.effort && <span className="ag-chip-eff">{model.effort}</span>}{model.tag && <span className={`ag-tag ${model.tag.tone}`}>{model.tag.label}</span>}</span> : <span className="ag-chip none">モデルは全体の決まりから</span>}
              <button type="button" className="tb-btn ag-team-edit" aria-label={`${name}の${title}を編集`} aria-expanded={isEditing} onClick={() => setEditing(isEditing ? null : key)}>{isEditing ? "閉じる" : "編集"}</button>
              {isEditing && <div className="ag-team-member-edit">{role !== "leader" && <label>担当を替える<AppSelect className="am-select ag-team-replace" aria-label={`${name}の${title}の担当を替える`} value="" onValueChange={id => { if (!id || !names.has(id) || isNewId(id) || members.some(m => m.agent_id === id)) return; onChange({ ...team, members: team.members.map(m => m === member ? { ...m, agent_id: id } : m) }); setEditing(null); }}><option value="">担当を替える</option>{[...names].filter(([id]) => !isNewId(id) && !members.some(m => m.agent_id === id)).map(([id, candidate]) => <option key={id} value={id}>{candidate}</option>)}</AppSelect></label>}<label>札<input aria-label={`${name}の${title}の札`} value={member.label ?? ""} onChange={event => update(members.map((m, i) => i === index ? { ...m, label: event.target.value || null } : m))} /></label>
                <div className="ag-team-member-actions"><button type="button" className="tb-btn" aria-label={`${name}の${title}を上へ`} disabled={index === 0} onClick={() => { const next = [...members]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; update(next); }}>↑</button>
                <button type="button" className="tb-btn" aria-label={`${name}の${title}を下へ`} disabled={index === members.length - 1} onClick={() => { const next = [...members]; [next[index + 1], next[index]] = [next[index], next[index + 1]]; update(next); }}>↓</button>
                <button type="button" className="tb-btn" aria-label={`${name}を${title}から外す`} onClick={() => { update(members.filter((_, i) => i !== index)); setEditing(null); }}>外す</button></div></div>}
            </div>;
          })}
          <AppSelect className="am-select" aria-label={`${title}担当を足す`} value="" onValueChange={id => { if (!id) return; const next = role === "leader" ? [] : members; update([...next, { agent_id: id, role, label: null, sort_order: next.length }]); }}><option value="">{role === "leader" && members.length ? "リーダーを替える" : `＋ ${title}担当を足す`}</option>{[...names].filter(([id]) => !members.some(m => m.agent_id === id)).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</AppSelect>
        </section>;
      })}
    </> : <section><h4>メンバー</h4>{group.members.map(id => <button type="button" className="linkbtn" key={id} onClick={() => onSelectAgent(id)}>{names.get(id) ?? "（不明な Agent）"}</button>)}</section>}
    <div className="act"><button type="button" className="tb-btn" onClick={onToggle}>{collapsed ? "開く" : "畳む"}</button>{team && <button type="button" className="tb-btn" onClick={onRemove}>{unsaved ? "取り消す（作らない）" : "チームをなくす"}</button>}</div>
  </>;
}

/**
 * The wide editor of the system prompt (職務・指示文). The texts are read from `editable` (never the list's
 * redacted / truncated copy); only the fields that differ from what was read are kept in the draft.
 */
export function PromptEditor({ agent, revision, edit, newBase, onClose, onApply }: { agent: Effective; revision: AgentRevision | null; edit: AgentEdit | undefined; newBase?: Record<TextField, string>; onClose: () => void; onApply: (patch: Pick<AgentEdit, "texts" | "textBase" | "textRevision">) => void }) {
  const open = true;
  // Known texts (already read for this version, or a new Agent's own) need no read.
  const known = edit?.textBase && (agent.isNew || edit.textRevision === revision?.id) ? { base: edit.textBase, revision: edit.textRevision } : agent.isNew || !revision ? { base: newBase ?? { mission: "", responsibility_summary: "", operational_instructions: "" }, revision: undefined } : null;
  const [state, setState] = useState<{ status: "loading" | "ready" | "error"; base: Record<TextField, string>; revision?: string }>(() => known ? { status: "ready", ...known } : { status: "loading", base: { mission: "", responsibility_summary: "", operational_instructions: "" } });
  const [values, setValues] = useState<Record<TextField, string>>(() => ({ ...(known?.base ?? { mission: "", responsibility_summary: "", operational_instructions: "" }), ...(edit?.texts ?? {}) }) as Record<TextField, string>);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (known || !revision) return;
    let active = true;
    readEditable(agent.id, revision.id).then(body => {
      if (!active) return;
      const base = { mission: body.mission, responsibility_summary: body.responsibility_summary, operational_instructions: body.operational_instructions };
      setState({ status: "ready", base, revision: revision.id }); setValues({ ...base, ...(edit?.texts ?? {}) });
    }).catch(() => { if (active) setState(current => ({ ...current, status: "error" })); });
    return () => { active = false; };
    // Read once per opening (and on 再読み込み).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [retry]);
  const redacted = TEXT_FIELDS.filter(field => values[field].includes(REDACTION_MARKER) && !state.base[field].includes(REDACTION_MARKER));
  const changed = TEXT_FIELDS.filter(field => values[field] !== state.base[field]);
  return <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }}>
    <DialogContent size="4xl" className="max-h-[calc(100dvh-2rem)] w-[min(72rem,calc(100vw-1.5rem))] overflow-y-auto sm:max-w-[min(72rem,calc(100vw-1.5rem))]">
      <DialogTitle>{agent.name} のシステムプロンプト（職務・指示文）</DialogTitle>
      <DialogDescription>変えた欄だけが、保存のときに新しい版へ入ります。保存は Agent Map の「保存」でまとめて行います。</DialogDescription>
      {state.status === "loading" && <p role="status" className="text-sm text-muted-foreground">本文を読み込み中…</p>}
      {state.status === "error" && <p role="alert" className="text-sm">本文を読み込めませんでした。<Button type="button" size="sm" variant="outline" onClick={() => { setState(current => ({ ...current, status: "loading" })); setRetry(value => value + 1); }}>再読み込み</Button></p>}
      {state.status === "ready" && <div className="grid gap-4">
        {TEXT_FIELDS.map(field => <label key={field} className="grid gap-1.5 text-sm">
          <span className="flex items-center gap-2 font-medium">{TEXT_LABELS[field]}{field === "operational_instructions" && <span className="text-xs font-normal text-muted-foreground">（システムプロンプトに入る業務指示）</span>}{changed.includes(field) && <span className="rounded-full border border-orange-500/50 px-1.5 text-xs text-orange-700 dark:text-orange-300">変更あり</span>}<span className="ml-auto text-xs font-normal text-muted-foreground">{values[field].length} / {TEXT_LIMITS[field]}</span></span>
          <textarea data-testid={`agent-prompt-${field}`} className="w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-[13px] leading-relaxed" rows={field === "operational_instructions" ? 16 : 4} maxLength={TEXT_LIMITS[field]} value={values[field]} onChange={event => setValues(current => ({ ...current, [field]: event.target.value }))} />
        </label>)}
        {redacted.length > 0 && <p role="alert" className="text-sm text-destructive">{redacted.map(field => TEXT_LABELS[field]).join("・")}に伏せ字（{REDACTION_MARKER}）が入っています。伏せ字の入った本文は保存できません。</p>}
      </div>}
      <div className="mt-4 flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onClose}>やめる</Button>
        <Button type="button" disabled={state.status !== "ready" || redacted.length > 0} onClick={() => { onApply({ texts: Object.fromEntries(changed.map(field => [field, values[field]])) as Partial<Record<TextField, string>>, textBase: state.base, textRevision: state.revision }); onClose(); }}>図に反映（{changed.length} 欄）</Button>
      </div>
    </DialogContent>
  </Dialog>;
}

/** The tool choice of the Agent editor (the same part), into the map's draft. */
export function ToolsEditor({ agent, onClose, onApply }: { agent: Effective; onClose: () => void; onApply: (toolIds: string[]) => void }) {
  const open = true;
  const [value, setValue] = useState<string[]>(agent.toolIds ?? []);
  return <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }}>
    <DialogContent size="3xl" className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
      <DialogTitle>{agent.name} の道具</DialogTitle>
      <DialogDescription>使える道具を選びます。権限上限に無い権限が要る道具は、選んでも使えません。</DialogDescription>
      <AgentToolPicker toolIds={value} capabilities={agent.capabilities} onChange={setValue} />
      <div className="mt-4 flex justify-end gap-2"><Button type="button" variant="ghost" onClick={onClose}>やめる</Button><Button type="button" onClick={() => { onApply(value); onClose(); }}>図に反映</Button></div>
    </DialogContent>
  </Dialog>;
}

/** 「＋ Agent」: a new Agent (or a copy) is a draft on the map until 保存. */
export function AddAgentDialog({ teams, owners, defaultOwner, sources, onClose, onAdd }: { teams: MapTeam[]; owners: { id: string; name: string }[]; defaultOwner: string; sources: Effective[]; onClose: () => void; onAdd: (value: { name: string; teamId: string | null; copyOf: string | null; activate: boolean }) => void }) {
  const open = true;
  const [name, setName] = useState(""); const [teamId, setTeamId] = useState(""); const [copyOf, setCopyOf] = useState(""); const [activate, setActivate] = useState(true);
  const owner = owners.find(item => item.id === defaultOwner)?.name ?? "自分";
  return <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }}>
    <DialogContent size="lg">
      <DialogTitle>Agent を足す</DialogTitle>
      <DialogDescription>図に下書きとして置きます。「保存」で作られ、最初の版になります（持ち主: {owner}）。</DialogDescription>
      <form className="grid gap-3 text-sm" onSubmit={event => { event.preventDefault(); if (name.trim()) { onAdd({ name: name.trim(), teamId: teamId || null, copyOf: copyOf || null, activate }); onClose(); } }}>
        <label className="grid gap-1"><span className="font-medium">名前</span><input autoFocus required maxLength={160} className="rounded-md border border-input bg-background px-3 py-2" value={name} onChange={event => setName(event.target.value)} /></label>
        <label className="grid gap-1"><span className="font-medium">中身（任意）</span><AppSelect aria-label="中身" className="rounded-md border border-input bg-background px-3 py-2" value={copyOf} onValueChange={setCopyOf}><option value="">空から作る</option>{sources.filter(item => !item.isNew && item.version).map(item => <option key={item.id} value={item.id}>{item.name} を複製</option>)}</AppSelect></label>
        <label className="grid gap-1"><span className="font-medium">チーム</span><AppSelect aria-label="チーム" className="rounded-md border border-input bg-background px-3 py-2" value={teamId} onValueChange={setTeamId}><option value="">（チーム未所属）</option>{teams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}</AppSelect></label>
        <label className="flex items-center gap-2"><Checkbox checked={activate} onCheckedChange={value => setActivate(value === true)} />保存したら有効にする</label>
        <div className="flex justify-end gap-2"><Button type="button" variant="ghost" onClick={onClose}>やめる</Button><Button type="submit" disabled={!name.trim()}>図に置く</Button></div>
      </form>
    </DialogContent>
  </Dialog>;
}
