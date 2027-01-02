"use client";

import { getModelEffortOptionsFromCatalog } from "@/lib/chat-session-route";
import { effortLabel } from "@/lib/effort-labels";
import { capabilityLabel } from "./agent-capability-labels";
import { Fragment } from "react";
import useSWR from "swr";
import Link from "next/link";
import { AGENT_COMPOSITION_PATH } from "@/components/settings/agent-map/agent-map-links";

import { ArrowDown, ArrowUp, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { routeLabel, WORK_ROLE_LABELS, WORK_ROLES, type ModelRoute, type WorkRole } from "@/lib/model-roles-api";
import {
  agentApi,
  type AgentDelegatePolicy,
  type AgentEffectiveRoute,
  type AgentModelOverrides,
  type AgentToolCatalogEntry,
  type AgentRecord,
} from "@/lib/agents-api";
import { AgentCheck, agentInputClass } from "./agent-fields";
import { FallbackConditionsEditor } from "./fallback-conditions-editor";
import { AppSelect } from "@/components/ui/app-select";
import { SearchableSelect, type SearchableSelectGroup } from "@/components/ui/searchable-select";
import { billingPermissionHref } from "@/components/settings/agent-map/agent-map-links";
import { expandBillingChoices, hiddenPaidProviders, modelRouteDisplayClass, type BillingContext, type ProviderBilling } from "@/lib/model-role-billing";
import { poolNames } from "@/components/settings/agent-map/agent-map-model";
import { pickerGroups, type PickerModel } from "@/lib/model-picker";
import { isChatUsableModel, uniqueBy } from "@/lib/model-purpose";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import type { LlmCatalogProvider } from "@/lib/chat-api";
import { useRouteOptions, routeValue, parseRoute } from "./route-options";

export const AGENT_ROLES = ["chat", "plan", "work", ...WORK_ROLES] as const;
export type AgentRole = typeof AGENT_ROLES[number];
const AGENT_ROLE_LABELS: Record<AgentRole, string> = { ...WORK_ROLE_LABELS, plan: "計画", work: "作業・修正" };

/**
 * The effort select of one route: only the values the model accepts (the catalog's per-model options, the same source
 * as the Chat page), 「既定」 first. A saved value that is not offered is kept and shown, never changed silently.
 * A model with no options has nothing to choose, so the field is disabled.
 */
export function EffortSelect({ label, options, value, onChange, disabled = false }: { label: string; options: string[]; value: string; onChange: (effort: string) => void; disabled?: boolean }) {
  const shown = [...new Set([...options, ...(value && !options.includes(value) ? [value] : [])])];
  return <AppSelect disabled={disabled || options.length === 0} aria-label={label} className={agentInputClass + " max-w-36"} value={value} onValueChange={onChange}>
    <option value="">推論の強さ: 既定</option>
    {shown.map(effort => <option key={effort} value={effort}>{effortLabel(effort)}</option>)}
  </AppSelect>;
}
const SOURCE_LABELS: Record<string, string> = {
  agent: "この Agent だけ上書き",
  global: "全体の表から継承",
  global_free_pool: "無料枠の共有枠 → 会話のモデル",
  inherit_chat: "会話のモデルを継承",
};
const TOOL_GROUP_LABELS: Record<string, string> = {
  workspace: "作業フォルダ", command: "コマンド", aoi: "AoiTalk", docs: "Docs", project: "プロジェクト", web: "Web",
  browser: "ブラウザ", media: "メディア", action: "外部操作", delegation: "委任", personal: "個人", capability: "その他",
  spotify: "Spotify", crowdworks: "CrowdWorks", agent: "エージェント", remote: "リモート",
};

const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", openrouter: "OpenRouter" };
/**
 * Options of a route select: each provider's models (OpenAI / OpenRouter as 「（無料枠）」), then the paid
 * 「（従量課金）」 routes in their own group at the end, only for providers that allow them.
 */
function routeGroups(providers: LlmCatalogProvider[], poolIds: string[], permissions: ProviderBilling | null, context: BillingContext | null): SearchableSelectGroup[] {
  const models = (provider: LlmCatalogProvider) => provider.models.filter(model => model.selection_kind !== "routing_profile" && isChatUsableModel(model));
  const choices = uniqueBy(expandBillingChoices(providers.flatMap(provider => models(provider).map(model => ({ provider, model }))), item => item.provider.id, item => item.model.id, permissions), ({ item, billing }) => `${item.provider.id.trim().toLowerCase()}|${item.model.id.trim().toLowerCase()}|${billing ?? ""}`);
  const items: PickerModel[] = choices.map(({ item: { provider, model }, billing }) => {
    const route: ModelRoute = { kind: "llm", provider: provider.id, model: model.id, ...(billing === "paid" ? { billing: "paid" as const } : {}) };
    return { value: routeValue(route), model: model.label || model.id, providerLabel: provider.label || provider.id, display: modelRouteDisplayClass(route, { permissions, context }) };
  });
  const pools: PickerModel[] = poolIds.map(id => ({ value: `pool:${id}`, model: poolNames[id] ?? id, providerLabel: "Free Team の共有枠", display: modelRouteDisplayClass({ kind: "pool", pool_id: id }) }));
  return pickerGroups([...items, ...pools]);
}

/** Once per editor: OpenAI / OpenRouter paid routes are not offered until allowed, and where to allow them. */
function PaidRoutesHint() {
  const { providers, permissions } = useRouteOptions();
  const hidden = hiddenPaidProviders(providers.map(provider => ({ id: provider.id, models: provider.models.filter(model => model.selection_kind !== "routing_profile").map(model => model.id) })), permissions);
  if (!hidden.length) return null;
  return <p className="text-xs text-muted-foreground">OpenAI・OpenRouter は「（無料枠）」の候補だけを出しています。従量課金で使うには、{hidden.map(id => PROVIDER_NAMES[id] ?? id).join("・")} の課金を「従量課金も可」にします。{hidden.map(id => <Link key={id} href={billingPermissionHref(id)} className="ml-1 underline">{hidden.length > 1 ? `${PROVIDER_NAMES[id] ?? id} を` : ""}許可する →</Link>)}</p>;
}

/** Shared ordered route editor for agent overrides and difficulty tiers. */
export function RouteListEditor({ label, routes, onChange, disabled = false, primaryCount }: { label: string; routes: ModelRoute[]; onChange: (routes: ModelRoute[]) => void; disabled?: boolean; /** 会話: the first N are the usual routes; a line marks where the backups start. */ primaryCount?: number }) {
  const { models, pools, providers, poolIds, permissions } = useRouteOptions();
  const billingContext = useFreeTeamBillingContext();
  const groups = routeGroups(providers, poolIds, permissions, billingContext);
  return <>
    {routes.map((route, index) => {
            const value = routeValue(route);
            const known = route.kind === "llm"
              ? expandBillingChoices(providers.flatMap(provider => provider.models.filter(model => model.selection_kind !== "routing_profile").map(model => ({ provider, model }))), item => item.provider.id, item => item.model.id, permissions)
                .some(({ item, billing }) => routeValue({ kind: "llm", provider: item.provider.id, model: item.model.id, ...(billing === "paid" ? { billing: "paid" as const } : {}) }) === value)
              : poolIds.some(id => `pool:${id}` === value);
            const catalog = route.kind === "llm" ? models : pools;
            const status = catalog.error ? "一覧を取得できません" : !catalog.data ? "一覧を読み込み中" : "一覧にありません";
            const replace = (next: ModelRoute) => onChange(routes.map((item, at) => at === index ? next : item));
            const move = (to: number) => { const next = [...routes]; [next[index], next[to]] = [next[to], next[index]]; onChange(next); };
            const divider = primaryCount != null && index === primaryCount && index > 0
              ? <div className="flex items-center gap-2 text-xs text-muted-foreground" data-testid="primary-count-divider"><span className="h-px flex-1 bg-border" />通常 {primaryCount} 本 ／ ここから予備<span className="h-px flex-1 bg-border" /></div> : null;
            return <Fragment key={index}>{divider}<div className="flex flex-wrap items-center gap-2 rounded-md bg-muted/40 p-2">
              <span className="text-xs">{index + 1}</span>
              <div className="min-w-0 basis-44 flex-1"><SearchableSelect disabled={disabled} aria-label={`${label}の候補${index + 1}`} className={agentInputClass} value={value} groups={known ? groups : [{ label: "現在の設定", options: [{ value, label: `${routeLabel(route)}（${route.kind === "llm" && route.billing === "paid" && catalog.data ? "未許可" : status}）` }] }, ...groups]} onValueChange={next => { const parsed = parseRoute(next); if (parsed) replace(parsed.kind === "llm" && route.kind === "llm" ? { ...parsed, effort: route.effort } : parsed); }} /></div>
              {route.kind === "llm" ? <EffortSelect disabled={disabled} label={`${label}の候補${index + 1}の推論の強さ`} options={getModelEffortOptionsFromCatalog(models.data, route.provider, route.model)} value={route.effort ?? ""} onChange={effort => replace({ ...route, effort: effort || null })} /> : null}
              <div className="flex shrink-0 items-center gap-1">
                <Button type="button" variant="outline" size="icon-sm" aria-label={`${label}の候補${index + 1}を上へ`} disabled={disabled || index === 0} onClick={() => move(index - 1)}><ArrowUp className="size-4" aria-hidden="true" /></Button>
                <Button type="button" variant="outline" size="icon-sm" aria-label={`${label}の候補${index + 1}を下へ`} disabled={disabled || index === routes.length - 1} onClick={() => move(index + 1)}><ArrowDown className="size-4" aria-hidden="true" /></Button>
                <Button type="button" variant="outline" size="icon-sm" disabled={disabled} aria-label={`${label}の候補${index + 1}を削除`} onClick={() => onChange(routes.filter((_, at) => at !== index))}><Trash2 className="size-4" aria-hidden="true" /></Button>
              </div>
            </div></Fragment>;
          })}
          <SearchableSelect aria-label={`${label}に候補を追加`} className={agentInputClass} disabled={disabled || routes.length >= 64} value="" placeholder="モデルまたは共有枠を追加" groups={groups} onValueChange={value => { const route = parseRoute(value); if (route) onChange([...routes, route]); }} />
  </>;
}

export function AgentModelOverrides({ overrides, effective, onChange, disabled = false }: {
  overrides: AgentModelOverrides;
  effective: Partial<Record<AgentRole, AgentEffectiveRoute>> | undefined;
  onChange: (next: AgentModelOverrides) => void;
  disabled?: boolean;
}) {
  const setRoutes = (role: AgentRole, routes: ModelRoute[]) => {
    const next = { ...overrides };
    if (!routes.length) delete next[role];
    else {
      const block = { ...overrides[role], routes };
      // 並べ替え・削除で通常の本数が本数を超えたら、本数に丸める。
      if (typeof block.primary_count === "number" && block.primary_count > routes.length) block.primary_count = routes.length;
      next[role] = block;
    }
    onChange(next);
  };
  return <section aria-label="役割ごとのモデル" className="space-y-2 rounded-lg border p-3 text-sm">
    <h4 className="inline-flex items-center gap-1 font-medium">役割ごとのモデル <Link href={AGENT_COMPOSITION_PATH} className="text-xs font-normal underline">全体の編成は 設定 › エージェント編成</Link><HelpPopover label="役割ごとのモデル"><p>実行時は1モデル、候補は複数と順序を設定可能。未設定の役割は他の設定済み候補を継承します。</p><p>実行開始前の型付き preflight エラーのうち、モデル・プロバイダーの利用不可、レート制限、接続タイムアウトが指定条件に合う場合、次の候補を試します。開始後の失敗や権限・プライバシーなどの拒否は対象外です。</p><p>従量課金への切替許可は認証情報や課金権限を付与しません。</p></HelpPopover></h4>
    <PaidRoutesHint />
    <AgentCheck label="難易度別の経路を使う" disabled={disabled} checked={overrides.difficulty_routing !== false} onChange={checked => onChange({ ...overrides, difficulty_routing: checked })} />
    <ul className="divide-y rounded-md border">
      {AGENT_ROLES.map(role => {
        const block = overrides[role];
        const routes = block?.routes ?? [];
        const current = effective?.[role];
        return <li key={role} className="space-y-2 p-3" data-agent-role={role}>
          <div className="flex items-center justify-between gap-2"><span className="font-medium">{AGENT_ROLE_LABELS[role]}</span>{routes.length ? <button type="button" className="text-xs underline" onClick={() => setRoutes(role, [])}>上書きを解除</button> : null}</div>
          {!routes.length && current?.route ? <p className="text-xs text-muted-foreground">今は {routeLabel(current.route)}（{SOURCE_LABELS[current.source] ?? current.source}）</p> : null}
          <RouteListEditor label={AGENT_ROLE_LABELS[role]} routes={routes} onChange={next => setRoutes(role, next)} disabled={disabled} primaryCount={role === "chat" && routes.length ? Math.max(1, Math.min(routes.length, block?.primary_count ?? 1)) : undefined} />
          {block ? <FallbackConditionsEditor disabled={disabled} idPrefix={`fallback-${role}`} value={block.fallback_on?.filter(code => code !== "authentication")} onChange={fallback_on => onChange({ ...overrides, [role]: { ...block, fallback_on } })} /> : null}
          {block ? <AppSelect aria-label={`${AGENT_ROLE_LABELS[role]}の従量課金の予備`} className={agentInputClass} disabled={disabled} value={block.allow_paid_fallback == null ? "inherit" : block.allow_paid_fallback ? "allow" : "deny"} onValueChange={value => { const next = { ...block }; if (value === "inherit") delete next.allow_paid_fallback; else next.allow_paid_fallback = value === "allow"; onChange({ ...overrides, [role]: next }); }}>
            <option value="inherit">従量課金の予備: 継承</option><option value="allow">従量課金の予備: 許可</option><option value="deny">従量課金の予備: 許可しない</option>
          </AppSelect> : null}
        </li>;
      })}
    </ul>
  </section>;
}

/** Tools shown to the Agent. The capability ceiling still decides what it may actually do. */
export function AgentToolPicker({ toolIds, capabilities, onChange }: { toolIds: string[]; capabilities: string[]; onChange: (next: string[]) => void }) {
  const catalog = useSWR("agent-tool-catalog", agentApi.toolCatalog, { shouldRetryOnError: false, revalidateOnFocus: false });
  const tools = catalog.data?.tools ?? [];
  const groups = [...new Set(tools.map(tool => tool.group))];
  const missing = (tool: AgentToolCatalogEntry) => tool.requires_capabilities.filter(capability => !capabilities.includes(capability));
  return <fieldset className="space-y-2 rounded-lg border p-3">
    <legend className="px-1 text-sm font-medium">使う tool</legend>
    {catalog.error ? <p className="text-xs text-destructive">tool の一覧を取得できません。</p> : null}
    {groups.map(group => <div key={group} className="space-y-1">
      <p className="text-xs font-semibold text-muted-foreground">{TOOL_GROUP_LABELS[group] ?? group}</p>
      <div className="grid gap-1 sm:grid-cols-2">{tools.filter(tool => tool.group === group).map(tool => {
        const lacking = missing(tool);
        return <div key={tool.id} title={tool.description}>
          <AgentCheck label={tool.label} checked={toolIds.includes(tool.id)}
            onChange={checked => onChange(checked ? [...toolIds, tool.id] : toolIds.filter(id => id !== tool.id))} />
          {lacking.length && toolIds.includes(tool.id) ? <p className="ml-6 text-[11px] text-amber-700 dark:text-amber-300">権限上限に {lacking.map(capabilityLabel).join("、")} が無いため使えません</p> : null}
        </div>;
      })}</div>
    </div>)}
  </fieldset>;
}

/** Which Agents `delegate` may hand work to. */
export function AgentDelegatePicker({ agentId, policy, onChange }: { agentId: string; policy: AgentDelegatePolicy; onChange: (next: AgentDelegatePolicy) => void }) {
  const agents = useSWR("agent-delegate-targets", agentApi.list, { shouldRetryOnError: false, revalidateOnFocus: false });
  const targets = (agents.data?.agents ?? []).filter((agent: AgentRecord) => agent.id !== agentId && agent.state !== "retired");
  const any = policy.agents === "any_owned";
  const chosen = Array.isArray(policy.agents) ? policy.agents : [];
  return <fieldset className="space-y-2 rounded-lg border p-3 text-sm">
    <legend className="px-1 font-medium">委任してよい Agent</legend>
    <AgentCheck label="同じ所有者の Agent すべて" checked={any} onChange={checked => onChange({ ...policy, agents: checked ? "any_owned" : [] })} />
    {!any ? <div className="grid gap-1 sm:grid-cols-2">{targets.map(agent => <AgentCheck key={agent.id} label={agent.display_name} checked={chosen.includes(agent.id)}
      onChange={checked => onChange({ ...policy, agents: checked ? [...chosen, agent.id] : chosen.filter(id => id !== agent.id) })} />)}</div> : null}
  </fieldset>;
}

export function sameJson(left: unknown, right: unknown): boolean {
  return JSON.stringify(left ?? null) === JSON.stringify(right ?? null);
}

export function overridesSummary(overrides: AgentModelOverrides | null | undefined): string {
  const entries = AGENT_ROLES.flatMap(role => { const value = overrides?.[role]; return value?.routes.length ? [[role, value] as const] : []; });
  return entries.length ? entries.map(([role, value]) => `${AGENT_ROLE_LABELS[role as AgentRole]}=${value!.routes.map(routeLabel).join(" → ")} (条件: ${value!.fallback_on == null ? "既定" : value!.fallback_on.length ? value!.fallback_on.join(", ") : "無効"})`).join("、") : "上書きなし";
}

export type { WorkRole };
